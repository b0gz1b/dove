"""
Pure voting logic: rule registry, ballot parsing, and evaluation on top of whalrus.
No Discord code in here, so it can be tested on its own.
"""
from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import Any, Callable

import numpy as np
import whalrus as w
from whalrus.utils.utils import cached_property  # Rule.delete_cache() only clears this kind

logging.getLogger().setLevel(logging.ERROR)  # whalrus warns about partial ballots

# Internal tie-breaks. Options reach whalrus as "00", "01"… in tie_break_order(), so this
# follows the poll's random draw, or the alphabetical order of names without one.
ASC = w.Priority.ASCENDING


class BallotError(ValueError):
    """Raised with a user-friendly message when a ballot can't be parsed."""


# ----------------------------------------------------------------------------
# Rule registry
# ----------------------------------------------------------------------------
# ballot kinds:
#   single   -> pick exactly one candidate
#   veto     -> pick exactly one candidate to veto
#   ranking  -> ranking, e.g. "B > A = C > D"
#   approval -> any subset of candidates
#   grades   -> a grade between 0 and max_grade for each candidate
@dataclass(frozen=True)
class RuleSpec:
    key: str
    label: str
    ballot: str
    blurb: str
    build: Callable[[list, set, dict], Any]  # (ballots, candidates, options) -> whalrus Rule
    group: str = ""
    needs: tuple[str, ...] = ()  # extra options this rule uses: "k", "points", "max_grade"
    strict_only: bool = False  # True if ties inside a ballot are not supported
    label_fr: str = ""
    blurb_fr: str = ""
    wikipedia_url: str = ""


def _tie_break(opt: dict):
    return opt.get("tie_break", ASC)


def _simple(cls, **extra):
    def f(ballots, cands, opt):
        return cls(ballots, candidates=cands, tie_break=_tie_break(opt), **extra)
    return f


def _PLUR():
    return w.RulePlurality(converter=w.ConverterBallotToPlurality(priority=w.Priority.ABSTAIN))


class _ScorerSplitVeto(w.Scorer):
    """One elimination vote per ballot, split equally between the options tied for last.
    Unlisted options are tied for last, so abstaining would let them survive (issue #115)."""

    @cached_property
    def scores_(self):
        last = self.ballot_.candidates_not_in_b or self.ballot_.as_weak_order[-1]
        return {c: Fraction(-1, len(last)) if c in last else 0 for c in self.candidates_}


def _SPLIT_VETO(*args, **kwargs):
    return w.RuleVeto(*args, **kwargs, converter=w.ConverterBallotToOrder(), scorer=_ScorerSplitVeto())


class _MatrixRankedPairs(w.MatrixRankedPairs):
    """whalrus 0.4.6 doesn't tell the options above a new pair what they now reach, so it
    misses later cycles. This keeps the full transitive closure (issue #114)."""

    @cached_property
    def as_array_(self):
        n = len(self.candidates_)
        above = np.eye(n, dtype=bool)  # above[i, j]: i is j, or is locked above j
        for c, d in self.edges_order_:
            i, j = self.candidates_indexes_[c], self.candidates_indexes_[d]
            if not above[j, i]:
                above |= np.outer(above[:, i], above[j, :])
        return (above & ~np.eye(n, dtype=bool)).astype(int).astype(object)


def _ranked_pairs(ballots, cands, opt):
    return w.RuleRankedPairs(ballots, candidates=cands, tie_break=_tie_break(opt),
                             matrix=_MatrixRankedPairs(tie_break=_tie_break(opt)))


def _irv(ballots, cands, opt):
    # A ballot whose top remaining choice is a tie (or that has run out of ranked
    # candidates) is "exhausted" for that round instead of being broken arbitrarily.
    return w.RuleIRV(ballots, candidates=cands, tie_break=_tie_break(opt), base_rule=_PLUR())


def _two_round(ballots, cands, opt):
    return w.RuleTwoRound(ballots, candidates=cands, tie_break=_tie_break(opt), rule1=_PLUR(), rule2=_PLUR())


def _coombs(ballots, cands, opt):
    return w.RuleCoombs(ballots, candidates=cands, tie_break=_tie_break(opt), base_rule=_SPLIT_VETO())


def _kim_roush(ballots, cands, opt):
    return w.RuleKimRoush(ballots, candidates=cands, tie_break=_tie_break(opt), base_rule=_SPLIT_VETO())


def _kapproval(ballots, cands, opt):
    return w.RuleKApproval(ballots, candidates=cands, tie_break=ASC, k=opt.get("k", 1))


def _positional(ballots, cands, opt):
    return w.RuleScorePositional(ballots, candidates=cands, tie_break=ASC,
                                 points_scheme=opt["points"])


def _range(ballots, cands, opt):
    scale = w.ScaleRange(0, opt.get("max_grade", 10))
    return w.RuleRangeVoting(ballots, candidates=cands, tie_break=ASC,
                             converter=w.ConverterBallotToGrades(scale=scale))


def _mj(ballots, cands, opt):
    return w.RuleMajorityJudgment(ballots, candidates=cands, tie_break=ASC,
                                  scale=w.ScaleRange(0, opt.get("max_grade", 10)))


_SPECS = [
    # --- one-choice rules
    RuleSpec("plurality", "Plurality (First-Past-The-Post)", "single",
             "Everyone picks one candidate. Most votes wins.", _simple(w.RulePlurality), "Simple"),
    RuleSpec("veto", "Veto (Anti-plurality)", "veto",
             "Everyone vetoes one candidate. Fewest vetoes wins.", _simple(w.RuleVeto), "Simple"),
    RuleSpec("approval", "Approval voting", "approval",
             "Approve as many candidates as you like. Most approvals wins.",
             _simple(w.RuleApproval), "Simple"),
    # --- graded
    RuleSpec("range", "Range voting (Score voting)", "grades",
             "Grade every candidate. Highest average grade wins.", _range, "Graded", ("max_grade",)),
    RuleSpec("majority_judgment", "Majority Judgment", "grades",
             "Grade every candidate. Highest median grade wins (ties broken by the "
             "usual majority-gauge procedure).", _mj, "Graded", ("max_grade",)),
    # --- scoring from rankings
    RuleSpec("borda", "Borda count", "ranking",
             "Points for each rank (last = 0 … first = n-1). Most points wins.",
             _simple(w.RuleBorda), "Positional"),
    RuleSpec("kapproval", "k-Approval", "ranking",
             "Your top k choices each get a point. Most points wins.",
             _kapproval, "Positional", ("k",), True),
    RuleSpec("positional", "Positional scoring (custom points)", "ranking",
             "You choose the points per rank, e.g. 5,3,1. Most points wins.",
             _positional, "Positional", ("points",), True),
    RuleSpec("bucklin_instant", "Bucklin (instant)", "ranking",
             "Compare each candidate's median Borda score; ties are broken by how many voters give "
             "the candidate at least that score. This is not the round-by-round majority-threshold variant.",
             _simple(w.RuleBucklinInstant), "Positional"),
    RuleSpec("bucklin_rounds", "Bucklin (by rounds)", "ranking",
             "Count support cumulatively by rank until at least one candidate exceeds 50%; then rank candidates "
             "by their support in that round.",
             _simple(w.RuleBucklinByRounds), "Positional"),
    # --- elimination
    RuleSpec("irv", "Instant-Runoff (IRV / Alternative Vote)", "ranking",
             "Repeatedly eliminate the candidate with the fewest first choices.",
             _irv, "Elimination"),
    RuleSpec("two_round", "Two-round system", "ranking",
             "Only first choices count in round one; the top two then face a plurality runoff, "
             "using each ballot's higher-ranked finalist.",
             _two_round, "Elimination"),
    RuleSpec("coombs", "Coombs", "ranking",
             "Repeatedly eliminate the candidate ranked last by the most voters.",
             _coombs, "Elimination"),
    RuleSpec("baldwin", "Baldwin", "ranking",
             "Repeatedly eliminate the candidate with the lowest Borda score.",
             _simple(w.RuleBaldwin), "Elimination"),
    RuleSpec("nanson", "Nanson", "ranking",
             "Repeatedly eliminate candidates with below-average Borda score.",
             _simple(w.RuleNanson),
             "Elimination"),
    RuleSpec("kim_roush", "Kim-Roush", "ranking",
             "Repeatedly eliminate every candidate that is ranked last more often than average.",
             _kim_roush, "Elimination"),
    # --- Condorcet family
    RuleSpec("condorcet", "Condorcet", "ranking",
             "A candidate who beats every other one head-to-head wins "
             "(if none exists, everybody is tied).", _simple(w.RuleCondorcet), "Condorcet"),
    RuleSpec("copeland", "Copeland", "ranking",
             "Score = head-to-head wins minus losses. Highest wins.",
             _simple(w.RuleCopeland), "Condorcet"),
    RuleSpec("maximin", "Maximin (Simpson-Kramer)", "ranking",
             "Rank by each candidate's worst head-to-head result.",
             _simple(w.RuleMaximin), "Condorcet"),
    RuleSpec("schulze", "Schulze", "ranking",
             "Strongest-path Condorcet method.", _simple(w.RuleSchulze), "Condorcet"),
    RuleSpec("ranked_pairs", "Ranked Pairs (Tideman)", "ranking",
             "Lock in the strongest head-to-head majorities that don't create a cycle.",
             _ranked_pairs, "Condorcet"),
    RuleSpec("black", "Black", "ranking",
             "Condorcet winner if one exists, otherwise Borda.", _simple(w.RuleBlack), "Condorcet"),
    RuleSpec("dodgson", "Simplified Dodgson", "ranking",
             "Approximates 'fewest swaps to become a Condorcet winner'.",
             _simple(w.RuleSimplifiedDodgson), "Condorcet"),
]

_RULE_LOCALIZATION = {
    "plurality": ("Pluralité (uninominal majoritaire)", "Chacun choisit une option. Celle qui obtient le plus de voix gagne.", "https://en.wikipedia.org/wiki/First-past-the-post_voting"),
    "veto": ("Vote par veto (anti-pluralité)", "Chacun oppose son veto à une option. Celle qui reçoit le moins de vetos gagne.", "https://en.wikipedia.org/wiki/Anti-plurality_voting"),
    "approval": ("Vote par approbation", "Approuvez autant d'options que vous le souhaitez. Celle qui reçoit le plus d'approbations gagne.", "https://en.wikipedia.org/wiki/Approval_voting"),
    "range": ("Vote par note (vote par plage)", "Notez chaque option. La meilleure moyenne l'emporte.", "https://en.wikipedia.org/wiki/Range_voting"),
    "majority_judgment": ("Jugement majoritaire", "Notez chaque option. La meilleure médiane l'emporte, avec départage par la procédure du jugement majoritaire.", "https://en.wikipedia.org/wiki/Majority_judgment"),
    "borda": ("Décompte de Borda", "Chaque rang rapporte des points (dernier = 0, premier = n−1). Le total le plus élevé gagne.", "https://en.wikipedia.org/wiki/Borda_count"),
    "kapproval": ("Vote par approbation k", "Chacune de vos k options préférées reçoit un point. Le total le plus élevé gagne.", "https://en.wikipedia.org/wiki/Approval_voting"),
    "positional": ("Décompte positionnel (barème personnalisé)", "Vous définissez les points de chaque rang, par exemple 5, 3, 1. Le total le plus élevé gagne.", "https://en.wikipedia.org/wiki/Positional_voting"),
    "bucklin_instant": ("Méthode de Bucklin (instantanée)", "On compare le score de Borda médian de chaque option ; en cas d'égalité, on compte les votants qui lui attribuent au moins ce score. Cette variante ne procède pas par tours successifs jusqu'à une majorité.", "https://en.wikipedia.org/wiki/Bucklin_voting"),
    "bucklin_rounds": ("Méthode de Bucklin (par tours)", "On cumule le soutien rang par rang jusqu'à ce qu'au moins une option dépasse 50 % ; les options sont ensuite classées selon leur soutien à ce tour.", "https://en.wikipedia.org/wiki/Bucklin_voting"),
    "irv": ("Vote alternatif (élimination instantanée)", "On élimine à répétition l'option ayant le moins de premiers choix.", "https://en.wikipedia.org/wiki/Instant-runoff_voting"),
    "two_round": ("Scrutin à deux tours", "Un premier tour à la pluralité, puis un second tour entre les deux options les mieux classées.", "https://en.wikipedia.org/wiki/Two-round_system"),
    "coombs": ("Méthode de Coombs", "On élimine à répétition l'option classée dernière par le plus grand nombre de votants.", "https://en.wikipedia.org/wiki/Coombs%27_method"),
    "baldwin": ("Méthode de Baldwin", "On élimine à répétition l'option ayant le plus faible score de Borda.", "https://en.wikipedia.org/wiki/Baldwin_method"),
    "nanson": ("Méthode de Nanson", "On élimine à répétition les options dont le score de Borda est inférieur à la moyenne.", "https://en.wikipedia.org/wiki/Nanson%27s_method"),
    "kim_roush": ("Méthode de Kim-Roush", "On élimine à répétition les options classées dernières plus souvent que la moyenne.", "https://en.wikipedia.org/wiki/Sequential_elimination_method"),
    "condorcet": ("Méthode de Condorcet", "Gagne l'option qui bat chacune des autres en duel. En l'absence d'une telle option, elles sont ex æquo.", "https://en.wikipedia.org/wiki/Condorcet_method"),
    "copeland": ("Méthode de Copeland", "Le score correspond aux duels gagnés moins les duels perdus. Le score le plus élevé gagne.", "https://en.wikipedia.org/wiki/Copeland%27s_method"),
    "maximin": ("Maximin (Simpson-Kramer)", "Les options sont classées selon leur résultat le plus faible en duel.", "https://en.wikipedia.org/wiki/Condorcet_method"),
    "schulze": ("Méthode de Schulze", "Méthode de Condorcet fondée sur les chemins les plus forts entre les options.", "https://en.wikipedia.org/wiki/Schulze_method"),
    "ranked_pairs": ("Paires classées (Tideman)", "On valide les majorités en duel les plus fortes tant qu'elles ne créent pas de cycle.", "https://en.wikipedia.org/wiki/Ranked_pairs"),
    "black": ("Méthode de Black", "Le gagnant de Condorcet l'emporte s'il existe ; sinon, le décompte de Borda est utilisé.", "https://en.wikipedia.org/wiki/Black%27s_method"),
    "dodgson": ("Méthode de Dodgson simplifiée", "Approxime le nombre minimal d'échanges de rang nécessaires pour devenir gagnant de Condorcet.", "https://en.wikipedia.org/wiki/Dodgson%27s_method"),
}
RULES: dict[str, RuleSpec] = {
    s.key: replace(s, label_fr=_RULE_LOCALIZATION[s.key][0],
                    blurb_fr=_RULE_LOCALIZATION[s.key][1],
                    wikipedia_url=_RULE_LOCALIZATION[s.key][2])
    for s in _SPECS
}

# Rules that can all be run on the same ranked ballots (used by "compare")
COMPARABLE_ON_RANKINGS = [s.key for s in _SPECS
                          if s.ballot == "ranking" and not s.needs]


# ----------------------------------------------------------------------------
# Ballot parsing
# ----------------------------------------------------------------------------
def _resolve(token: str, candidates: list[str]) -> str:
    """Turn '2', 'bob', 'Bob' into a candidate name."""
    token = token.strip()
    if not token:
        raise BallotError("Empty candidate name.")
    if token.isdecimal():
        i = int(token)
        if 1 <= i <= len(candidates):
            return candidates[i - 1]
        raise BallotError(f"No candidate number **{i}** (valid: 1–{len(candidates)}).")
    lowered = {c.lower(): c for c in candidates}
    if token.lower() in lowered:
        return lowered[token.lower()]
    # unique prefix match
    matches = [c for c in candidates if c.lower().startswith(token.lower())]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise BallotError(f"“{token}” is ambiguous: {', '.join(matches)}.")
    raise BallotError(f"Unknown candidate “{token}”.")


def parse_ranking(text: str, candidates: list[str], strict_only: bool = False) -> list[list[str]]:
    """
    'B > A = C > D'  ->  [['B'], ['A','C'], ['D']]   (a weak order, best first)
    Candidates left out are considered ranked below everyone listed (tied).
    Accepts numbers instead of names. Separator for ties: '=' or '~'.
    """
    text = text.strip()
    if not text:
        raise BallotError("Your ranking is empty.")
    levels, seen = [], set()
    for chunk in re.split(r"\s*>\s*", text):
        group = []
        for tok in re.split(r"\s*[=~]\s*", chunk):
            c = _resolve(tok, candidates)
            if c in seen:
                raise BallotError(f"**{c}** appears twice in your ranking.")
            seen.add(c)
            group.append(c)
        if strict_only and len(group) > 1:
            raise BallotError("This rule needs a strict ranking: separate candidates with `>` only "
                              "(no `=` or `~`).")
        levels.append(group)
    rest = [c for c in candidates if c not in seen]
    if rest:
        if strict_only:
            raise BallotError("This rule needs a **complete** ranking. Missing: " + ", ".join(rest))
        levels.append(rest)
    return levels


def parse_grades(text: str, candidates: list[str], max_grade: int) -> dict[str, int]:
    """One 'name: grade' per line (or comma-separated). Every candidate must be graded."""
    grades: dict[str, int] = {}
    for part in re.split(r"[\n,;]+", text):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"^(.*?)\s*[:=]\s*(-?\d+)\s*$", part)
        if not m:
            raise BallotError(f"Couldn't read “{part}”. Use `name: grade`.")
        c = _resolve(m.group(1), candidates)
        g = int(m.group(2))
        if not 0 <= g <= max_grade:
            raise BallotError(f"Grade for **{c}** must be between 0 and {max_grade}.")
        if c in grades:
            raise BallotError(f"**{c}** is graded twice.")
        grades[c] = g
    missing = [c for c in candidates if c not in grades]
    if missing:
        raise BallotError("Please grade every candidate. Missing: " + ", ".join(missing))
    return grades


def parse_points(text: str, n_candidates: int) -> list[int]:
    try:
        pts = [int(x) for x in re.split(r"[\s,;]+", text.strip()) if x]
    except ValueError:
        raise BallotError("Points must be whole numbers like `5,3,1`.")
    if not pts:
        raise BallotError("Give at least one number, e.g. `5,3,1`.")
    if len(pts) > n_candidates:
        raise BallotError("More point values than candidates.")
    if any(p < 0 for p in pts) or pts != sorted(pts, reverse=True):
        raise BallotError("Points must be non-negative and non-increasing, e.g. `5,3,1`.")
    return pts


# ----------------------------------------------------------------------------
# Storing ballots in a JSON-friendly form, and turning them into whalrus ballots
# ----------------------------------------------------------------------------
# stored form per kind:
#   single/veto: "name"        ranking: [["A"],["B","C"]]
#   approval:    ["A","B"]     grades:  {"A": 7, ...}
def to_whalrus_ballot(kind: str, data: Any, candidates: list[str]):
    cset = set(candidates)
    if kind == "single":
        return w.BallotPlurality(data, candidates=cset)
    if kind == "veto":
        return w.BallotVeto(data, candidates=cset)
    if kind == "ranking":
        return w.BallotOrder([set(level) for level in data], candidates=cset)
    if kind == "approval":
        return w.BallotLevels({c: (1 if c in data else 0) for c in candidates}, candidates=cset)
    if kind == "grades":
        return w.BallotLevels(dict(data), candidates=cset)
    raise ValueError(kind)


# ----------------------------------------------------------------------------
# Evaluation
# ----------------------------------------------------------------------------
@dataclass
class RoundResult:
    stage: str
    order: list[list[str]]
    scores: dict[str, str]


@dataclass
class Outcome:
    rule_key: str
    winners: list[str]               # all co-winners (len > 1  => tie)
    order: list[list[str]]           # weak order, best first
    scores: dict[str, str] | None    # printable scores if the rule has numeric ones
    tie_broken_to: str | None = None # co-winner that comes first in tie_break_order()
    error: str | None = None
    rounds: list[RoundResult] = field(default_factory=list)
    # True if settling the ties inside the method in another order would change the winners.
    tie_break_decided: bool = False


def _fmt_score(x) -> str:
    return str(x)


def tie_break_order(candidates: list[str], seed: str | None) -> list[str]:
    """Order used to settle ties inside a method; whoever comes first is favoured.

    Anyone can recompute it from the published seed, so the formula must never change.
    Polls closed before seeds existed have none and keep the alphabetical order.
    """
    if seed is None:
        return sorted(candidates)
    return sorted(candidates, key=lambda c: hashlib.sha256(f"{seed}\0{c}".encode()).digest())


def _rename(data: Any, aliases: dict[str, str]) -> Any:
    """Apply `aliases` to the option names of a stored ballot, whatever its kind."""
    if isinstance(data, dict):
        return {aliases[c]: grade for c, grade in data.items()}
    if isinstance(data, list):
        return [_rename(item, aliases) for item in data]
    return aliases[data]


def _prepare(kind: str, raw_ballots: list, order: list[str]) -> tuple[list, dict[str, str]]:
    """Return whalrus ballots in which options are named by their rank in `order`,
    and the mapping from these aliases to the real names."""
    names = {f"{i:02d}": c for i, c in enumerate(order)}
    aliases = {c: alias for alias, c in names.items()}
    return [to_whalrus_ballot(kind, _rename(b, aliases), list(names)) for b in raw_ballots], names


def _run(rule_key: str, builder, wballots: list, names: dict[str, str]) -> Outcome:
    def real(level) -> list[str]:
        return sorted(names[alias] for alias in level)

    try:
        rule = builder(wballots, set(names))
        order = [real(level) for level in rule.order_]
        winners = real(rule.cowinners_)
        scores = None
        if rule_key != "majority_judgment":  # its "scores" are opaque tuples
            try:
                scores = {names[c]: _fmt_score(x) for c, x in dict(rule.scores_).items()}
            except Exception:
                scores = None
        tie_to = names[rule.winner_] if len(winners) > 1 else None
        rounds = []
        if rule_key == "two_round":
            first_round = (
                rule.elimination_rounds_[0].rule_
                if rule.elimination_rounds_
                else rule.second_round_
            )
            for stage, round_rule in (
                ("first_round", first_round),
                ("runoff", rule.second_round_),
            ):
                round_scores = round_rule.gross_scores_
                rounds.append(
                    RoundResult(
                        stage,
                        [real(level) for level in round_rule.order_],
                        {names[c]: _fmt_score(score) for c, score in round_scores.items()},
                    )
                )
        return Outcome(rule_key, winners, order, scores, tie_to, rounds=rounds)
    except Exception as e:  # whalrus can raise on exotic cases; never crash the bot
        return Outcome(rule_key, [], [], None, error=f"{type(e).__name__}: {e}")


# Methods that settle ties between options before they reach a result
_INTERNAL_TIE_RULES = {"irv", "two_round", "coombs", "baldwin", "ranked_pairs"}


def _other_orders(order: list[str]):
    """Tie-break orders worth trying to see if another one changes the winners: favour each
    option in turn. Trying all n! orders is impossible, so a rare case may be missed."""
    yield order[::-1]
    for favoured in order:
        rest = [c for c in order if c != favoured]
        yield [favoured, *rest]
        yield [favoured, *reversed(rest)]


def evaluate(rule_key: str, kind: str, raw_ballots: list, candidates: list[str],
             options: dict | None = None, seed: str | None = None) -> Outcome:
    spec = RULES[rule_key]
    options = options or {}
    if not raw_ballots:
        return Outcome(rule_key, [], [], None, error="No ballots were cast.")
    order = tie_break_order(candidates, seed)

    def run(order: list[str], **extra) -> Outcome:
        wballots, names = _prepare(kind, raw_ballots, order)
        return _run(rule_key, lambda b, c: spec.build(b, c, options | extra), wballots, names)

    outcome = run(order)
    # UNAMBIGUOUS makes whalrus fail as soon as it has to break a tie, which spares most
    # polls the other runs.
    if (rule_key in _INTERNAL_TIE_RULES and not outcome.error
            and run(order, tie_break=w.Priority.UNAMBIGUOUS).error):
        outcome.tie_break_decided = any(
            run(other).winners != outcome.winners for other in _other_orders(order)
        )
    return outcome


# Extra rules that can be derived from *ranked* ballots in "compare" mode
_DERIVED = {
    "plurality": ("Plurality (top choice only)", lambda b, c: w.RulePlurality(
        b, candidates=c, tie_break=ASC,
        converter=w.ConverterBallotToPlurality(priority=w.Priority.ABSTAIN))),
    "veto": ("Veto (last choice only)", lambda b, c: _SPLIT_VETO(
        b, candidates=c, tie_break=ASC)),
}


def compare_rankings(raw_ballots: list, candidates: list[str],
                     seed: str | None = None) -> dict[str, Outcome]:
    """Run every option-free rule on the same ranked ballots. Returns {label: Outcome}."""
    results: dict[str, Outcome] = {}
    if not raw_ballots:
        return results
    wballots, names = _prepare("ranking", raw_ballots, tie_break_order(candidates, seed))
    for key, (label, builder) in _DERIVED.items():
        results[label] = _run(key, builder, wballots, names)
    for key in COMPARABLE_ON_RANKINGS:
        results[RULES[key].label] = evaluate(key, "ranking", raw_ballots, candidates, seed=seed)
    return results


# ----------------------------------------------------------------------------
# Candidate list validation (used when creating an election)
# ----------------------------------------------------------------------------
FORBIDDEN_CHARS = set(">=~:;,")


def parse_candidates(text: str) -> list[str]:
    names = [n.strip() for n in text.split(",") if n.strip()]
    if not 2 <= len(names) <= 25:
        raise BallotError("Give between 2 and 25 candidates, separated by commas.")
    result, seen = [], set()
    for raw in names:
        name = parse_candidate_name(raw)
        if name.lower() in seen:
            raise BallotError(f"Duplicate candidate: {name}.")
        seen.add(name.lower())
        result.append(name)
    return result


def parse_candidate_name(name: str) -> str:
    """Validate one candidate name using the same rules as poll creation."""
    n = name.strip()
    if not n:
        raise BallotError("Empty candidate name.")
    if len(n) > 60:
        raise BallotError(f"“{n[:20]}…” is too long (max 60 characters).")
    if n.isdigit():
        raise BallotError(f"“{n}”: candidate names can't be purely numeric "
                          "(numbers are used as shortcuts when voting).")
    bad = FORBIDDEN_CHARS & set(n)
    if bad:
        raise BallotError(f"“{n}” contains a reserved character ({' '.join(sorted(bad))}). "
                          "Candidates can't contain `> = ~ : ; ,`.")
    return n
