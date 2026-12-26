"""
Pure voting logic: rule registry, ballot parsing, and evaluation on top of whalrus.
No Discord code in here, so it can be tested on its own.
"""
from __future__ import annotations

import hashlib
import itertools
import logging
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import Any, Callable

import numpy as np
import whalrus as w
from whalrus.utils.utils import cached_property  # Rule.delete_cache() only clears this kind
from whalrus.utils.utils import NiceDict

import phragmen
import tie_search

logging.getLogger().setLevel(logging.ERROR)  # whalrus warns about partial ballots

# Internal tie-breaks. Options reach whalrus as "00", "01"… in tie_break_order(), so this
# follows the poll's random draw, or the alphabetical order of names without one.
ASC = w.Priority.ASCENDING


# Polls remember the version they were created with, so a change to a method never changes the
# result of an existing poll.
#   0: polls created before versions existed
#   1: see _CHANGED_RULES (issues #116 and #117)
CURRENT_RULES = 1

# Methods that count differently in each version than in the one before
_CHANGED_RULES = {
    1: {"irv", "two_round", "bucklin_rounds", "coombs", "nanson", "majority_judgment"},
}


def rules_changed_since(rule_key: str, version: int) -> bool:
    """Tell whether a method counts differently now than in the given version."""
    return any(rule_key in rules for n, rules in _CHANGED_RULES.items() if n > version)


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
    # (ballots, candidates, options) -> whalrus Rule. None: counted by phragmen.py
    build: Callable[[list, set, dict], Any] | None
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


class _RuleSplitPlurality(w.RulePlurality):
    """One vote per ballot, split equally between the options tied for first (issue #116).
    A ballot that ties every remaining option can't tell them apart, and counts for none."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, converter=w.ConverterBallotToOrder(), **kwargs)

    @cached_property
    def _gross_scores_and_weights_quicker_(self):
        scores = {c: 0 for c in self.candidates_}
        for ballot in self.profile_converted_:
            levels = ballot.as_weak_order
            first = levels[0] if levels else ()
            if len(first) == 1:
                scores[next(iter(first))] += 1
            elif len(first) < len(scores):
                for c in first:
                    scores[c] += Fraction(1, len(first))
        total = len(self.profile_converted_)
        return {"gross_scores": NiceDict(scores),
                "weights": NiceDict({c: total for c in scores})}


def _PLUR(opt: dict):
    if opt["rules"] >= 1:
        return _RuleSplitPlurality(tie_break=ASC)
    # A ballot whose top remaining choice is a tie abstains in that round.
    return w.RulePlurality(converter=w.ConverterBallotToPlurality(priority=w.Priority.ABSTAIN),
                           tie_break=ASC)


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
    return w.RuleIRV(ballots, candidates=cands, tie_break=_tie_break(opt), base_rule=_PLUR(opt))


def _two_round(ballots, cands, opt):
    return w.RuleTwoRound(ballots, candidates=cands, tie_break=_tie_break(opt), rule1=_PLUR(opt),
                          rule2=_PLUR(opt))


class _RuleCoombsMajority(w.RuleCoombs):
    """Coombs, stopping as soon as an option has more than half of the first choices (issue
    #117). The other options keep the order in which they would have been eliminated."""

    @cached_property
    def order_(self):
        order = super().order_
        for elimination in self.eliminations_:
            firsts = _PLUR({"rules": 1})(
                self.profile_converted_, candidates=elimination.rule_.candidates_
            ).gross_scores_
            total = len(self.profile_converted_)
            # Ballots that tie every remaining option are split between them all.
            shared = Fraction(total - sum(firsts.values()), len(firsts))
            for c, votes in firsts.items():
                if 2 * (votes + shared) > total:
                    return [{c}, *(level - {c} for level in order if level != {c})]
        return order


def _nanson(ballots, cands, opt):
    # Nanson's own text eliminates options at the average too (issue #117).
    elimination = w.EliminationBelowAverage(strict=opt["rules"] < 1)
    return w.RuleNanson(ballots, candidates=cands, tie_break=_tie_break(opt), elimination=elimination)


def _coombs(ballots, cands, opt):
    rule = _RuleCoombsMajority if opt["rules"] >= 1 else w.RuleCoombs
    return rule(ballots, candidates=cands, tie_break=_tie_break(opt), base_rule=_SPLIT_VETO())


def _kim_roush(ballots, cands, opt):
    return w.RuleKimRoush(ballots, candidates=cands, tie_break=_tie_break(opt), base_rule=_SPLIT_VETO())


def _bucklin_rounds(ballots, cands, opt):
    # Since version 1, an option left out of a ballot never gets its support (issue #116).
    scorer = w.ScorerBucklin(unordered_receive_points=opt["rules"] < 1)
    return w.RuleBucklinByRounds(ballots, candidates=cands, tie_break=_tie_break(opt), scorer=scorer)


def _kapproval(ballots, cands, opt):
    return w.RuleKApproval(ballots, candidates=cands, tie_break=ASC, k=opt.get("k", 1))


def _positional(ballots, cands, opt):
    return w.RuleScorePositional(ballots, candidates=cands, tie_break=ASC,
                                 points_scheme=opt["points"])


def _range(ballots, cands, opt):
    scale = w.ScaleRange(0, opt.get("max_grade", 10))
    return w.RuleRangeVoting(ballots, candidates=cands, tie_break=ASC,
                             converter=w.ConverterBallotToGrades(scale=scale))


class _RuleMedianRemoval(w.RuleMajorityJudgment):
    """Majority Judgment as its authors define it: tied options are compared after removing one
    median grade at a time, so only identical grades stay tied (issue #117)."""

    @cached_property
    def scores_(self):
        grades = {c: [] for c in self.candidates_}
        for ballot in self.profile_converted_:
            for c in self.candidates_:
                grades[c].append(ballot.as_dict[c])
        scores = {}
        for c, left in grades.items():
            left.sort()
            scores[c] = tuple(left.pop((len(left) - 1) // 2) for _ in range(len(left)))
        return scores

    def compare_scores(self, one, another):
        return (one > another) - (one < another)


def _mj(ballots, cands, opt):
    rule = _RuleMedianRemoval if opt["rules"] >= 1 else w.RuleMajorityJudgment
    return rule(ballots, candidates=cands, tie_break=ASC,
                                  scale=w.ScaleRange(0, opt.get("max_grade", 10)))


# Ends the Bucklin (by rounds) description, in English and French. Only true since version 1.
NO_SUPPORT_NOTES = (" An option left out of a ballot gets no support from it.",
                    " Une option omise d'un bulletin n'en reçoit aucun soutien.")

_SPECS = [
    # --- one-choice rules
    RuleSpec("plurality", "Plurality (First-Past-The-Post)", "single",
             "Everyone picks one option. Most votes wins.", _simple(w.RulePlurality), "Simple"),
    RuleSpec("veto", "Veto (Anti-plurality)", "veto",
             "Everyone votes against one option. The fewest votes against wins.", _simple(w.RuleVeto), "Simple"),
    RuleSpec("approval", "Approval voting", "approval",
             "Approve as many options as you like. Most approvals wins.",
             _simple(w.RuleApproval), "Simple"),
    # --- graded
    RuleSpec("range", "Range voting (Score voting)", "grades",
             "Grade every option. Highest average grade wins.", _range, "Graded", ("max_grade",)),
    RuleSpec("majority_judgment", "Majority Judgment", "grades",
             "Grade every option. Highest median grade wins. Ties are broken by removing one "
             "median grade at a time.", _mj, "Graded", ("max_grade",)),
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
             "Compare each option's median Borda score; ties are broken by how many voters give "
             "the option at least that score. This is not the round-by-round majority-threshold variant.",
             _simple(w.RuleBucklinInstant), "Positional"),
    RuleSpec("bucklin_rounds", "Bucklin (by rounds)", "ranking",
             "Count support cumulatively by rank until at least one option exceeds 50%; then rank options "
             "by their support in that round." + NO_SUPPORT_NOTES[0],
             _bucklin_rounds, "Positional"),
    # --- elimination
    RuleSpec("irv", "Instant-Runoff (IRV / Alternative Vote)", "ranking",
             "Repeatedly eliminate the option with the fewest first choices.",
             _irv, "Elimination"),
    RuleSpec("two_round", "Two-round system", "ranking",
             "Only first choices count in round one; the top two then face a plurality runoff, "
             "using each ballot's higher-ranked finalist.",
             _two_round, "Elimination"),
    RuleSpec("coombs", "Coombs", "ranking",
             "Repeatedly eliminate the option ranked last by the most voters, until one has a "
             "majority of first choices.",
             _coombs, "Elimination"),
    RuleSpec("baldwin", "Baldwin", "ranking",
             "Repeatedly eliminate the option with the lowest Borda score.",
             _simple(w.RuleBaldwin), "Elimination"),
    RuleSpec("nanson", "Nanson", "ranking",
             "Repeatedly eliminate options with a Borda score at or below the average.",
             _nanson, "Elimination"),
    RuleSpec("kim_roush", "Kim-Roush", "ranking",
             "Repeatedly eliminate every option that is ranked last more often than average.",
             _kim_roush, "Elimination"),
    # --- Condorcet family
    RuleSpec("condorcet", "Condorcet", "ranking",
             "An option that beats every other one head-to-head wins "
             "(if none exists, all options are tied).", _simple(w.RuleCondorcet), "Condorcet"),
    RuleSpec("copeland", "Copeland", "ranking",
             "One point per head-to-head win, half a point per tie. Most points wins.",
             _simple(w.RuleCopeland), "Condorcet"),
    RuleSpec("maximin", "Maximin (Simpson-Kramer)", "ranking",
             "Rank by each option's worst head-to-head result.",
             _simple(w.RuleMaximin), "Condorcet"),
    RuleSpec("schulze", "Schulze", "ranking",
             "Condorcet method based on the strongest paths between options. A head-to-head win "
             "counts by its margin.", _simple(w.RuleSchulze), "Condorcet"),
    RuleSpec("ranked_pairs", "Ranked Pairs (Tideman)", "ranking",
             "Lock in the strongest head-to-head majorities that don't create a cycle.",
             _ranked_pairs, "Condorcet"),
    RuleSpec("black", "Black", "ranking",
             "Condorcet winner if one exists, otherwise Borda.", _simple(w.RuleBlack), "Condorcet"),
    RuleSpec("dodgson", "Simplified Dodgson", "ranking",
             "Approximates 'fewest swaps to become a Condorcet winner'.",
             _simple(w.RuleSimplifiedDodgson), "Condorcet"),
    # --- several winners
    RuleSpec("phragmen", "Phragmén (several winners)", "approval",
             "Fills several seats fairly. Each seat goes to the option whose supporters have had "
             "the least so far, so that each group gets about its share.",
             None, "Several winners", ("k",)),
]

_RULE_LOCALIZATION = {
    "plurality": ("Pluralité (uninominal majoritaire)", "Chacun choisit une option. Celle qui obtient le plus de voix gagne.", "https://en.wikipedia.org/wiki/First-past-the-post_voting"),
    "veto": ("Vote par veto (anti-pluralité)", "Chacun oppose son veto à une option. Celle qui reçoit le moins de vetos gagne.", "https://en.wikipedia.org/wiki/Anti-plurality_voting"),
    "approval": ("Vote par approbation", "Approuvez autant d'options que vous le souhaitez. Celle qui reçoit le plus d'approbations gagne.", "https://en.wikipedia.org/wiki/Approval_voting"),
    "range": ("Vote par notes (vote par valeurs)", "Notez chaque option. La meilleure moyenne l'emporte.", "https://en.wikipedia.org/wiki/Range_voting"),
    "majority_judgment": ("Jugement majoritaire", "Notez chaque option. La meilleure médiane l'emporte. Les égalités sont départagées en retirant une note médiane à la fois.", "https://en.wikipedia.org/wiki/Majority_judgment"),
    "borda": ("Décompte de Borda", "Chaque rang rapporte des points (dernier = 0, premier = n−1). Le total le plus élevé gagne.", "https://en.wikipedia.org/wiki/Borda_count"),
    "kapproval": ("Vote par k-approbation", "Chacune de vos k options préférées reçoit un point. Le total le plus élevé gagne.", "https://en.wikipedia.org/wiki/Approval_voting"),
    "positional": ("Décompte positionnel (barème personnalisé)", "Vous définissez les points de chaque rang, par exemple 5, 3, 1. Le total le plus élevé gagne.", "https://en.wikipedia.org/wiki/Positional_voting"),
    "bucklin_instant": ("Méthode de Bucklin (instantanée)", "On compare le score de Borda médian de chaque option ; en cas d'égalité, on compte les votants qui lui attribuent au moins ce score. Cette variante ne procède pas par tours successifs jusqu'à une majorité.", "https://en.wikipedia.org/wiki/Bucklin_voting"),
    "bucklin_rounds": ("Méthode de Bucklin (par tours)", "On cumule le soutien rang par rang jusqu'à ce qu'au moins une option dépasse 50\u00a0% ; les options sont ensuite classées selon leur soutien à ce tour." + NO_SUPPORT_NOTES[1], "https://en.wikipedia.org/wiki/Bucklin_voting"),
    "irv": ("Vote alternatif (second tour instantané)", "On élimine à répétition l'option ayant le moins de premiers choix.", "https://en.wikipedia.org/wiki/Instant-runoff_voting"),
    "two_round": ("Scrutin à deux tours", "Seuls les premiers choix comptent au premier tour. Au second, chaque bulletin soutient celle des deux options en tête qu'il classe le mieux.", "https://en.wikipedia.org/wiki/Two-round_system"),
    "coombs": ("Méthode de Coombs", "On élimine à répétition l'option classée dernière par le plus grand nombre de votants, jusqu'à ce qu'une option ait la majorité des premiers choix.", "https://en.wikipedia.org/wiki/Coombs%27_method"),
    "baldwin": ("Méthode de Baldwin", "On élimine à répétition l'option ayant le plus faible score de Borda.", "https://en.wikipedia.org/wiki/Baldwin_method"),
    "nanson": ("Méthode de Nanson", "On élimine à répétition les options dont le score de Borda est inférieur ou égal à la moyenne.", "https://en.wikipedia.org/wiki/Nanson%27s_method"),
    "kim_roush": ("Méthode de Kim-Roush", "On élimine à répétition les options classées dernières plus souvent que la moyenne.", "https://en.wikipedia.org/wiki/Sequential_elimination_method"),
    "condorcet": ("Méthode de Condorcet", "Gagne l'option qui bat chacune des autres en duel. En l'absence d'une telle option, elles sont ex æquo.", "https://en.wikipedia.org/wiki/Condorcet_method"),
    "copeland": ("Méthode de Copeland", "Un point par duel gagné, un demi-point par duel à égalité. Le total le plus élevé gagne.", "https://en.wikipedia.org/wiki/Copeland%27s_method"),
    "maximin": ("Maximin (Simpson-Kramer)", "Les options sont classées selon leur résultat le plus faible en duel.", "https://en.wikipedia.org/wiki/Minimax_Condorcet_method"),
    "schulze": ("Méthode de Schulze", "Méthode de Condorcet fondée sur les chemins les plus forts entre les options. Un duel gagné compte selon son écart de voix.", "https://en.wikipedia.org/wiki/Schulze_method"),
    "ranked_pairs": ("Méthode de Tideman (paires classées)", "On valide les majorités en duel les plus fortes tant qu'elles ne créent pas de cycle.", "https://en.wikipedia.org/wiki/Ranked_pairs"),
    "black": ("Méthode de Black", "Le gagnant de Condorcet l'emporte s'il existe ; sinon, le décompte de Borda est utilisé.", "https://en.wikipedia.org/wiki/Black%27s_method"),
    "dodgson": ("Méthode de Dodgson simplifiée", "Approxime le nombre minimal d'échanges de rang nécessaires pour devenir gagnant de Condorcet.", "https://en.wikipedia.org/wiki/Dodgson%27s_method"),
    "phragmen": ("Phragmén (plusieurs élus)", "Attribue plusieurs sièges de façon équitable. Chaque siège va à l'option dont les partisans ont le moins obtenu jusque-là, pour que chaque groupe ait à peu près sa part.", "https://en.wikipedia.org/wiki/Phragmen%27s_voting_rules"),
}
RULES: dict[str, RuleSpec] = {
    s.key: replace(s, label_fr=_RULE_LOCALIZATION[s.key][0],
                    blurb_fr=_RULE_LOCALIZATION[s.key][1],
                    wikipedia_url=_RULE_LOCALIZATION[s.key][2])
    for s in _SPECS
}

# Rules that work without choosing `k` or `points`, for forms that don't ask for them
RULES_WITHOUT_SETTINGS = [s.key for s in _SPECS if not {"k", "points"} & set(s.needs)]

# Rules that can all be run on the same ranked ballots (used by "compare")
COMPARABLE_ON_RANKINGS = [s.key for s in _SPECS
                          if s.ballot == "ranking" and not s.needs]


# ----------------------------------------------------------------------------
# Option names
# ----------------------------------------------------------------------------
# clean_name() is what gets saved for a new option; name_key() is only used to compare. Saved
# names are never rewritten: the tie-break draw depends on them.
_ZWNJ, _ZWJ = "\u200c", "\u200d"
# Format characters that are drawn (Arabic number signs, hieroglyph layout, and the like)
_VISIBLE_FORMAT = re.compile("[\u0600-\u0605\u06dd\u070f\u0890\u0891\u08e2"
                             "\U000110bd\U000110cd\U00013430-\U0001345f]")
# Drawn as nothing without being format characters
_BLANK = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u2065\u3164\uffa0\ufff0-\ufff8"
                    "\U000e0080-\U000e00ff\U000e01f0-\U000e0fff]")
# Variation selectors, and the Mongolian vowel separator that works like one
_SELECTORS = "\u180b-\u180f\ufe00-\ufe0f\U000e0100-\U000e01ef"
_SELECTOR = re.compile(f"[{_SELECTORS}]")
# Tag characters only show after a black flag, to make the flag of a region
_TAGS = re.compile("(\U0001f3f4[\U000e0020-\U000e007e]+\U000e007f)|[\U000e0000-\U000e007f]")
_PICTOGRAPH = re.compile("[\u2194\u2195\u2600-\u27bf\u2b00-\u2bff\U0001f000-\U0001faff]")
# Spaces and blank Braille cells, which show nothing at either end of a name
_OUTER_BLANKS = re.compile("^[\\s\u2800]+|[\\s\u2800]+$")
# Scripts in which a joiner changes how letters are drawn: Arabic, Syriac, N'Ko, Indic,
# Myanmar, Khmer and Mongolian
_JOINING = re.compile("[\u0600-\u08ff\u0900-\u0dff\u1000-\u109f\u1780-\u18af"
                      "\ufb50-\ufdff\ufe70-\ufefc]")


def _joins_letters(char: str) -> bool:
    return bool(_JOINING.fullmatch(char)) and unicodedata.category(char)[0] in "LMN"


def _joins_pictographs(before: str, after: str) -> bool:
    """Tell whether a joiner between these texts is part of an emoji."""
    before = _SELECTOR.sub("", before)
    return bool(_PICTOGRAPH.fullmatch(before[-1:]) and _PICTOGRAPH.fullmatch(after[:1]))


def _drop_invisible(char: str) -> str:
    if char in (_ZWNJ, _ZWJ) or _SELECTOR.fullmatch(char) or "\U000e0000" <= char <= "\U000e007f":
        return char  # depends on what is around
    category = unicodedata.category(char)
    if category in ("Cc", "Zl", "Zp"):
        return " " if char.isspace() else ""
    if category == "Cs" or (category == "Cf" and not _VISIBLE_FORMAT.fullmatch(char)):
        return ""
    return "" if _BLANK.fullmatch(char) else char


def clean_name(text: str) -> str:
    """Write a name in Unicode NFC, without invisible and direction-control characters.

    Joiners and variation selectors stay where they can change what is drawn.
    """
    text = "".join(map(_drop_invisible, unicodedata.normalize("NFC", text)))
    text = _TAGS.sub(lambda m: m.group(1) or "", text)
    kept = ""
    for i, char in enumerate(text):
        before, after = kept[-1:], text[i + 1:i + 2]
        if char == _ZWJ and _joins_pictographs(kept, after):
            keep = True
        elif char in (_ZWNJ, _ZWJ):
            # After a virama, a joiner also matters at the end of a word.
            keep = _joins_letters(before) and (
                _joins_letters(after) or unicodedata.combining(before) == 9)
        elif _SELECTOR.fullmatch(char):
            # Not on plain text, except in keycaps such as 1️⃣
            keep = bool(_OUTER_BLANKS.sub("", before)) and before not in (_ZWNJ, _ZWJ) and not (
                _SELECTOR.fullmatch(before)) and (
                not before.isascii() or (before in "0123456789#*" and after == "\u20e3"))
        else:
            keep = True
        if keep:
            kept += char
    kept = _OUTER_BLANKS.sub("", unicodedata.normalize("NFC", kept))
    # Selectors and blanks alone show nothing.
    return kept if _OUTER_BLANKS.sub("", _SELECTOR.sub("", kept)) else ""


def name_key(text: str) -> str:
    """Return what two names must share to count as the same one."""
    text = _SELECTOR.sub("", clean_name(text)).replace(_ZWNJ, "")
    text = "".join(
        char for i, char in enumerate(text)
        if char != _ZWJ or _joins_pictographs(text[:i], text[i + 1:])
    )
    # All spaces are equal, however many, and so is a blank Braille cell.
    return " ".join(unicodedata.normalize("NFC", text.casefold()).replace("\u2800", " ").split())


# The number a name starts with: "2 €" and "2nd" start with 2, "20 km" and "2.5 km" don't
_LEADING_NUMBER = re.compile(r"(\d+)(?![.,'’٫]?\d)")


def _numbered_names(number: int, candidates: list[str]) -> list[str]:
    """Return the options that typing `number` could mean, when that isn't clear.

    The first is the option with that number; the others have names starting with it.
    """
    target = candidates[number - 1]
    others = []
    for name in candidates:
        start = _LEADING_NUMBER.match(clean_name(name))
        if name != target and start and int(start.group(1)) == number:
            others.append(name)
    return [target, *others] if others else []


# Names can contain them, except when typed in `candidates`, which separates options with commas
LIST_SEPARATORS = set(",;")


def has_list_separator(names: list[str]) -> bool:
    return any(LIST_SEPARATORS & set(name) for name in names)


def ballot_reference(candidate: str, candidates: list[str]) -> str:
    """Return what to prefill to vote for an option: its number, or its name if that is unclear."""
    number = candidates.index(candidate) + 1
    return candidate if _numbered_names(number, candidates) else str(number)


def has_unclear_numbers(candidates: list[str]) -> bool:
    return any(_numbered_names(i, candidates) for i in range(1, len(candidates) + 1))


# ----------------------------------------------------------------------------
# Ballot parsing
# ----------------------------------------------------------------------------
def _quote(text: str) -> str:
    """Repeat typed text or a name in a BallotError: short, and without formatting the message."""
    if len(text) > 60:  # an option's name always fits
        text = text[:50] + "…"
    # Links stay as they are: Discord doesn't format them, and would show the backslashes.
    return re.sub(r"(https?://\S+)|([\\*_~`|\[])",
                  lambda m: m[1] or "\\" + m[2], text)


def _quote_all(names: list[str]) -> str:
    """List names in a BallotError, leaving out the last ones if a message can't hold them."""
    shown, length = [], 0
    marks = has_list_separator(names)  # otherwise, nobody could tell where a name ends
    for name in map(_quote, names):
        if marks:
            name = f"“{name}”"
        length += len(name) + 2
        if length > 1000:
            return ", ".join(shown) + ", …"
        shown.append(name)
    return ", ".join(shown)


def _resolve(token: str, candidates: list[str]) -> str:
    """Turn '2', 'bob', 'Bob' into a candidate name."""
    token = token.strip()
    if not token:
        raise BallotError("An option has no name.")
    if token in candidates:  # only an exact match wins over look-alikes in older polls
        return token
    number = clean_name(token)
    if number.isdecimal():  # unlike isdigit(), refuses "²", which int() can't read
        i = int(number)
        if not 1 <= i <= len(candidates):
            raise BallotError(f"There is no option **{_quote(number)}** (choose from 1 to {len(candidates)}).")
        unclear = _numbered_names(i, candidates)
        if unclear:
            raise BallotError(f"“{_quote(number)}” could be an option number or the start of a name. "
                              f"Write the full name: {_quote_all(unclear)}.")
        return candidates[i - 1]
    key, lowered = name_key(token), token.lower()
    if not key:
        raise BallotError("An option has no name.")
    matches = [c for c in candidates if name_key(c) == key]
    if not matches:  # unique prefix match, also as typed for names saved without normalisation
        matches = [c for c in candidates
                   if name_key(c).startswith(key) or c.lower().startswith(lowered)]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise BallotError(f"“{_quote(token)}” is ambiguous: {_quote_all(matches)}.")
    raise BallotError(f"There is no option “{_quote(token)}”.")


def blank_ballot() -> dict:
    """Return the ballot of someone who takes part without choosing, whatever the poll's kind.

    It is never counted. No other ballot looks like it: grades name at least two options.
    """
    return {"blank": True}


def is_blank(ballot) -> bool:
    return isinstance(ballot, dict) and ballot == blank_ballot()


def in_poll_order(kind: str, ballot, candidates: list[str]):
    """Write a ballot without the order in which its options were typed.

    That order means nothing for the count, but it could tell whose ballot it is.
    """
    if is_blank(ballot):
        return ballot
    position = {c: i for i, c in enumerate(candidates)}

    def ordered(names):
        return sorted(names, key=lambda c: position.get(c, len(position)))

    if kind == "ranking":
        return [ordered(level) for level in ballot]
    if kind == "grades":
        return {c: ballot[c] for c in ordered(ballot)}
    return ordered(ballot) if kind == "approval" else ballot


def parse_ranking(text: str, candidates: list[str], strict_only: bool = False,
                  listed_only: bool = False) -> list[list[str]]:
    """
    'B > A = C > D'  ->  [['B'], ['A','C'], ['D']]   (a weak order, best first)
    Candidates left out are considered ranked below everyone listed (tied). With `listed_only`,
    they are not in the result; the count then adds them (see _complete_ranking).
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
                raise BallotError(f"**{_quote(c)}** appears twice in your ranking.")
            seen.add(c)
            group.append(c)
        if strict_only and len(group) > 1:
            raise BallotError("This method doesn't allow ties: separate the options with `>` "
                              "only.")
        levels.append(group)
    rest = [c for c in candidates if c not in seen]
    if rest:
        if strict_only:
            raise BallotError("This method needs every option ranked. Missing: " + _quote_all(rest))
        if not listed_only:
            levels.append(rest)
    return in_poll_order("ranking", levels, candidates)


# Words for the grades 0 to 5 of a poll whose options have `grade_words`, worst first
GRADE_WORDS = {
    "en": ("Reject", "Poor", "Fairly good", "Good", "Very good", "Excellent"),
    "fr": ("À rejeter", "Passable", "Assez bien", "Bien", "Très bien", "Excellent"),
}
BEST_WORD = len(GRADE_WORDS["en"]) - 1


def _loose_key(name: str) -> str:
    """Like name_key, for a name typed with other spaces around colons or other final commas."""
    return re.sub(r"\s*:\s*", ":", name_key(name)).rstrip(",; ")


def parse_grades(text: str, candidates: list[str], max_grade: int) -> dict[str, int]:
    """One 'name: grade' per line (or comma-separated). Every candidate must be graded.

    When a name contains a comma or a semicolon, only line breaks separate the grades.
    """
    grades: dict[str, int] = {}
    one_per_line = has_list_separator(candidates)
    keys = {_loose_key(c) for c in candidates}
    for part in re.split(r"\n" if one_per_line else r"[\n,;]+", text):
        part = part.strip()
        if one_per_line:
            part = part.rstrip(",; ")
        if not part:
            continue
        unreadable = BallotError(
            f"Couldn't read “{_quote(part)}”. Write one `name: grade` per line, because some option names "
            "contain commas or semicolons."
            if one_per_line
            else f"Couldn't read “{_quote(part)}”. Use `name: grade`."
        )
        m = re.match(r"^(.*?)\s*[:=]\s*(-?\d+)\s*$", part)
        # A whole name such as "Dune: 2" is an option without a grade, not "Dune" graded 2.
        if not m or (_loose_key(part) in keys and _loose_key(m.group(1)) not in keys):
            raise unreadable
        try:
            c = _resolve(m.group(1), candidates)
        except BallotError:
            if one_per_line and re.search(r"[:=]\s*-?\d+\s*[,;]", m.group(1)):
                raise unreadable from None  # several grades on one line
            raise
        g = int(m.group(2))
        if not 0 <= g <= max_grade:
            raise BallotError(f"Grade for **{_quote(c)}** must be between 0 and {max_grade}.")
        if c in grades:
            raise BallotError(f"**{_quote(c)}** is graded twice.")
        grades[c] = g
    missing = [c for c in candidates if c not in grades]
    if missing:
        raise BallotError("Grade every option. Missing: " + _quote_all(missing))
    return in_poll_order("grades", grades, candidates)


def parse_points(text: str, n_candidates: int) -> list[int]:
    """Read a scale of points, and complete it with zeros to the number of options.

    Only for new scales: polls saved with a scale that this refuses must still count.
    """
    try:
        pts = [int(x) for x in re.split(r"[\s,;]+", text.strip()) if x]
    except ValueError:
        raise BallotError("Points must be whole numbers, like `5,3,1`.")
    if not pts:
        raise BallotError("Give at least one number, like `5,3,1`.")
    if len(pts) > n_candidates:
        raise BallotError("There are more point values than options.")
    if any(p < 0 for p in pts) or pts != sorted(pts, reverse=True):
        raise BallotError("Points can't be negative or go up from one rank to the next. "
                          "Example: `5,3,1`.")
    if pts[0] > 1000:  # hundreds of digits don't fit in the poll's message
        raise BallotError("Points can't be more than 1000.")
    scale = pts + [0] * (n_candidates - len(pts))
    if len(set(scale)) == 1:
        given = ",".join(map(str, pts))
        raise BallotError(f"With {n_candidates} options, the points `{given}` give every option "
                          "the same score, whatever people vote. Use points that differ, such as "
                          "`5,3,1`.")
    return scale


# ----------------------------------------------------------------------------
# Storing ballots in a JSON-friendly form, and turning them into whalrus ballots
# ----------------------------------------------------------------------------
# stored form per kind:
#   single/veto: "name"        ranking: [["A"],["B","C"]]
#   approval:    ["A","B"]     grades:  {"A": 7, ...}
# Since version 1 of the rules, options left out of a ranking are not stored. Older ballots end
# with a level that ties them, exactly as if the voter had tied them for last.
def left_out(ranking: list[list[str]], candidates: list[str]) -> list[str]:
    listed = {c for level in ranking for c in level}
    return [c for c in candidates if c not in listed]


def _complete_ranking(ranking: list[list[str]], candidates: list[str]) -> list[list[str]]:
    rest = left_out(ranking, candidates)
    return [*ranking, rest] if rest else ranking


def assume_left_out(ranking: list[list[str]]) -> list[list[str]]:
    """Read several options tied for last in an older ballot as options the voter left out."""
    return ranking[:-1] if len(ranking) > 1 and len(ranking[-1]) > 1 else ranking


class RankingDraft:
    """A ranking built one option at a time. Its `ballot` is what `parse_ranking` would give for
    the same ranking typed, with the same `strict_only` and `listed_only`.

    With `strict_only`, the last option left is added by itself: it can't go anywhere else.
    """

    def __init__(self, candidates: list[str], ranking: list[list[str]] | None = None,
                 *, strict_only: bool = False, listed_only: bool = False):
        self.candidates = list(candidates)
        self.strict_only = strict_only
        self.listed_only = listed_only
        self.start_over()
        for level in ranking or []:  # a saved ballot, replayed so that it can be undone
            tie = False
            for option in level:
                if self.add(option):
                    if tie:
                        self.tie()
                    tie = True
        self.added_for_voter = None

    def start_over(self) -> None:
        self._tiers: list[list[str]] = []
        self._history: list[list[list[str]]] = []
        self.added_for_voter: str | None = None

    @property
    def ranking(self) -> list[list[str]]:
        """What is ranked so far, best first."""
        return in_poll_order("ranking", self._tiers, self.candidates)

    @property
    def missing(self) -> list[str]:
        return left_out(self._tiers, self.candidates)

    def add(self, option: str) -> bool:
        """Rank an option below the others. Do nothing if it is already ranked."""
        if option not in self.missing:
            return False
        self._remember()
        self._tiers.append([option])
        rest = self.missing
        if self.strict_only and len(rest) == 1:
            self._tiers.append(rest)
            self.added_for_voter = rest[0]
        return True

    @property
    def can_tie(self) -> bool:
        """Tell whether the last option is below another one that it could be tied with."""
        return not self.strict_only and len(self._tiers) > 1 and len(self._tiers[-1]) == 1

    def tie(self) -> None:
        """Tie the last option with the one before."""
        if not self.can_tie:
            return
        self._remember()
        self._tiers[-2:] = [self._tiers[-2] + self._tiers[-1]]

    @property
    def can_undo(self) -> bool:
        return bool(self._history)

    def undo(self) -> None:
        if self._history:
            self._tiers = self._history.pop()
            self.added_for_voter = None

    def _remember(self) -> None:
        self._history.append([list(level) for level in self._tiers])
        self.added_for_voter = None

    @property
    def can_save(self) -> bool:
        return bool(self._tiers) and not (self.strict_only and self.missing)

    def ballot(self) -> list[list[str]]:
        if not self.can_save:
            raise ValueError("This ranking can't be saved yet.")
        rest = self.missing
        levels = self._tiers if self.listed_only or not rest else [*self._tiers, rest]
        return in_poll_order("ranking", levels, self.candidates)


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
NO_BALLOTS = "No ballots were cast."


@dataclass
class RoundResult:
    stage: str
    order: list[list[str]]
    scores: dict[str, str]  # exact numbers of votes


@dataclass
class Outcome:
    rule_key: str
    winners: list[str]               # all co-winners (len > 1  => tie, unless there are `seats`)
    order: list[list[str]]           # weak order, best first
    scores: dict[str, str] | None    # exact scores, such as "1/2", if the rule shows any
    tie_broken_to: str | None = None # co-winner that comes first in tie_break_order()
    error: str | None = None
    rounds: list[RoundResult] = field(default_factory=list)
    # True if settling the ties inside the method in another order would change the winners.
    tie_break_decided: bool = False
    # True if it would keep the winners but change the order of the places below them.
    lower_places_drawn: bool = False
    score_unit: str = ""  # what `scores` counts, a key of _SCORE_TEXTS
    ranking_note: str = ""  # sentence to translate and show under the ranking
    # Only for a method with several winners. `winners` are then the options elected for sure, and
    # can be empty. `order` puts them first, then the options tied for a seat, then the others.
    seats: phragmen.Seats | None = None


# ----------------------------------------------------------------------------
# Scores
# ----------------------------------------------------------------------------
def _scores(rule) -> dict:
    return dict(rule.scores_)


def _totals(rule) -> dict:
    # The sums that whalrus divides by the ballots it counted to get its averages
    return dict(rule.gross_scores_)


def _negated_totals(rule) -> dict:
    return {c: -x for c, x in _totals(rule).items()}


def _times_ballots(rule) -> dict:
    # For rules without gross_scores_ whose averages are over every ballot
    return {c: x * len(rule.profile_converted_) for c, x in dict(rule.scores_).items()}


def _negated_times_ballots(rule) -> dict:
    return {c: -x for c, x in _times_ballots(rule).items()}


def _medians(rule) -> dict:
    # Majority Judgment: the count compares these (the lower median of an even number of grades)
    # before anything else, in every version of the rules.
    return {c: score[0] for c, score in rule.scores_.items()}


# How each method's score is shown: (unit, how to read it from the whalrus rule).
# Methods left out have no score to show. two_round only has scores in its rounds.
_RULE_SCORES: dict[str, tuple[str, Callable[[Any], dict]]] = {
    "plurality": ("votes", _totals),
    "veto": ("votes_against", _negated_totals),
    "approval": ("approvals", _totals),
    "range": ("average", _scores),
    "majority_judgment": ("median_grade", _medians),
    "borda": ("points", _totals),
    "kapproval": ("points", _totals),
    "positional": ("points", _totals),
    "bucklin_instant": ("median", _scores),  # (median, voters)
    "bucklin_rounds": ("votes", _times_ballots),
    "copeland": ("points", _scores),
    "maximin": ("worst_duel", _times_ballots),
    "dodgson": ("duel_deficit", _negated_times_ballots),
    "ranked_pairs": ("options_below", _scores),
}

# unit -> (singular, plural). These are also the keys of the translations.
_SCORE_TEXTS = {
    "votes": ("{n} vote", "{n} votes"),
    "votes_against": ("{n} vote against", "{n} votes against"),
    "approvals": ("{n} approval", "{n} approvals"),
    "points": ("{n} point", "{n} points"),
    "average": ("average {n}", "average {n}"),
    "median_grade": ("median grade {n}", "median grade {n}"),
    "median": ("median {n}, {voters} voter", "median {n}, {voters} voters"),
    "worst_duel": ("worst duel: {n} vote", "worst duel: {n} votes"),
    "duel_deficit": ("{n} vote behind in lost duels", "{n} votes behind in lost duels"),
    "options_below": ("above {n} option", "above {n} options"),
}


# How Majority Judgment orders options that have the same median grade
_MEDIAN_REMOVAL_NOTE = ("Options with the same median grade are ordered by removing median "
                        "grades one at a time.")
_MEDIAN_SHARES_NOTE = ("Options with the same median grade are ordered by their shares of grades "
                       "above and below it.")


def _median_note(rule, order: list[list[str]], scores: dict[str, str]) -> str:
    """Say how equal medians were told apart, if any were: options that stay tied don't count."""
    medians = [scores[level[0]] for level in order]
    if len(medians) == len(set(medians)):
        return ""
    return _MEDIAN_REMOVAL_NOTE if isinstance(rule, _RuleMedianRemoval) else _MEDIAN_SHARES_NOTE


def format_number(value, *, decimals: int = 2, trim: bool = True) -> str:
    """Write an exact number with at most `decimals` decimals, or always that many if not
    `trim`."""
    text = f"{float(round(Fraction(value), decimals)):.{decimals}f}"
    return text.rstrip("0").rstrip(".") if trim else text


_MAX_DECIMALS = 6  # enough to tell apart the averages of a million ballots


def decimals_needed(values) -> int:
    """Decimals with which the different numbers of a list don't read the same (at least two)."""
    distinct = {Fraction(value) for value in values}
    for decimals in range(2, _MAX_DECIMALS):
        if len({format_number(x, decimals=decimals) for x in distinct}) == len(distinct):
            return decimals
    return _MAX_DECIMALS


def score_parts(exact: str) -> tuple[str, str]:
    """Split an exact score in its number and its number of voters, "" for most methods."""
    number, _, voters = exact.strip("()").partition(", ")
    return number, voters


def score_decimals(scores) -> int:
    """decimals_needed for a list of exact scores, as in Outcome.scores."""
    return decimals_needed(score_parts(exact)[0] for exact in scores)


def is_singular(count, language: str) -> bool:
    """Tell whether a text about this many things takes the singular."""
    # French keeps it below two: "0 point", "1,5 point".
    return count < 2 if language == "fr" else count == 1


def score_message(unit: str, exact: str, language: str = "en", *,
                  decimals: int = 2) -> tuple[str, dict[str, str]]:
    """Return the English text to translate for a score of Outcome.scores, and its values."""
    number, voters = score_parts(exact)
    values = {"n": format_number(number, decimals=decimals, trim=unit != "average")}
    if voters:
        values["voters"] = format_number(voters)
    counted = Fraction(values.get("voters", values["n"]))
    return _SCORE_TEXTS[unit][0 if is_singular(counted, language) else 1], values


def _fmt_score(x) -> str:
    """Write a score exactly: "3", "1/2", or "(1/2, 2)" for a median and its voters."""
    if isinstance(x, tuple):
        return f"({', '.join(map(_fmt_score, x))})"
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


def _prepare(kind: str, raw_ballots: list, order: list[str],
             listed_only: bool = False) -> tuple[list, dict[str, str]]:
    """Return whalrus ballots in which options are named by their rank in `order`,
    and the mapping from these aliases to the real names. Options left out of a ranking are
    tied for last, unless `listed_only`."""
    if kind == "ranking" and not listed_only:
        raw_ballots = [_complete_ranking(b, order) for b in raw_ballots]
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
        scores, unit = None, ""
        if rule_key in _RULE_SCORES:
            unit, read = _RULE_SCORES[rule_key]
            try:
                scores = {names[c]: _fmt_score(x) for c, x in read(rule).items()}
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
        note = (_median_note(rule, order, scores)
                if rule_key == "majority_judgment" and scores else "")
        return Outcome(rule_key, winners, order, scores, tie_to, rounds=rounds, score_unit=unit,
                       ranking_note=note)
    except Exception as e:  # whalrus can raise on exotic cases; never crash the bot
        return Outcome(rule_key, [], [], None, error=f"{type(e).__name__}: {e}")


# Methods that settle ties between options before they reach a result
_INTERNAL_TIE_RULES = {"irv", "two_round", "coombs", "baldwin", "ranked_pairs"}


def _other_orders(order: list[str]):
    """Tie-break orders worth trying to see if another one changes the winners: favour each
    option in turn. Trying all n! orders is impossible, so a rare case may be missed. For
    elimination methods, this is only used if the exact search of tie_search is too long."""
    yield order[::-1]
    for favoured in order:
        rest = [c for c in order if c != favoured]
        yield [favoured, *rest]
        yield [favoured, *reversed(rest)]


def _evaluate_seats(rule_key: str, raw_ballots: list, candidates: list[str], options: dict,
                    order: list[str]) -> Outcome:
    seats = phragmen.fill_seats(raw_ballots, candidates, options.get("k", 1), order)
    others = [c for c in candidates if c not in seats.elected and c not in seats.tied]
    approvals = Counter(c for ballot in raw_ballots for c in set(ballot))
    return Outcome(
        rule_key, seats.elected, [level for level in (seats.elected, seats.tied, others) if level],
        {c: str(approvals[c]) for c in candidates}, score_unit="approvals", seats=seats,
    )


def evaluate(rule_key: str, kind: str, raw_ballots: list, candidates: list[str],
             options: dict | None = None, seed: str | None = None,
             rules_version: int = CURRENT_RULES) -> Outcome:
    spec = RULES[rule_key]
    options = (options or {}) | {"rules": rules_version}
    listed_only = rule_key == "bucklin_rounds" and rules_version >= 1
    if not raw_ballots:
        return Outcome(rule_key, [], [], None, error=NO_BALLOTS)
    order = tie_break_order(candidates, seed)
    if spec.build is None:
        return _evaluate_seats(rule_key, raw_ballots, candidates, options, order)

    def run(order: list[str], **extra) -> Outcome:
        wballots, names = _prepare(kind, raw_ballots, order, listed_only)
        return _run(rule_key, lambda b, c: spec.build(b, c, options | extra), wballots, names)

    outcome = run(order)
    # UNAMBIGUOUS makes whalrus fail as soon as it has to break a tie, which spares most
    # polls the other runs.
    if (rule_key in _INTERNAL_TIE_RULES and not outcome.error
            and run(order, tie_break=w.Priority.UNAMBIGUOUS).error):
        decided = search = None
        reordered = False
        if rule_key in tie_search.ELIMINATION_RULES:
            rankings = [_complete_ranking(b, order) for b in raw_ballots]
            search = tie_search.Search(rule_key, rankings, order, rules_version)
            decided = search.other_winner(outcome.winners)
        if decided is None:
            decided = False
            for other in map(run, _other_orders(order)):
                if other.winners != outcome.winners:
                    decided = True
                    break
                reordered = reordered or other.order != outcome.order
        outcome.tie_break_decided = decided
        if not decided:
            outcome.lower_places_drawn = (
                search.other_order(outcome.winners) if search else reordered
            )
    return outcome


# ----------------------------------------------------------------------------
# The rounds of the elimination methods
# ----------------------------------------------------------------------------
ROUND_RULES = {"irv", "coombs", "baldwin", "nanson", "kim_roush"}
# These rounds eliminate one option each, so the tie-break settles a tie for last place. The
# others eliminate every option that is tied.
_ONE_BY_ONE = {"irv", "coombs", "baldwin"}
# These rounds count how often an option is ranked last: the higher, the worse.
LAST_PLACE_RULES = {"coombs", "kim_roush"}


def compares_pairs(rule_key: str) -> bool:
    """Tell whether a method compares the options two by two."""
    return RULES[rule_key].group == "Condorcet"


def shows_count(rule_key: str) -> bool:
    """Tell whether `count_rounds` can show how a method counted."""
    return rule_key in ROUND_RULES or rule_key == "phragmen"


@dataclass
class CountRound:
    """One round of a count. Options that are eliminated together can still be ranked apart."""

    # What the round counted, for each option still in: first choices, Borda points, or ballots
    # ranking it last (LAST_PLACE_RULES). First choices if `majority`.
    scores: dict[str, Fraction]
    eliminated: list[list[str]] = field(default_factory=list)  # weak order, best first
    winners: list[str] = field(default_factory=list)  # only in the last round
    average: Fraction | None = None  # of the scores, if the method eliminates by it
    drawn: bool = False  # the tie-break settled a tie for last place
    # Coombs: an option has more than half of the first choices, which ends the count. The
    # others stay in the order of the eliminations that would have followed.
    majority: bool = False
    then: list[list[str]] = field(default_factory=list)
    then_drawn: bool = False


def implied_order(rounds: list[CountRound]) -> list[list[str]]:
    """The ranking that the rounds lead to, best first."""
    last = rounds[-1]
    order = [last.winners, *(last.then if last.majority else last.eliminated)]
    for earlier in reversed(rounds[:-1]):
        order += earlier.eliminated
    return order


def count_rounds(rule_key: str, raw_ballots: list, candidates: list[str],
                 options: dict | None = None, seed: str | None = None,
                 rules_version: int = CURRENT_RULES) -> list[CountRound]:
    """Return the rounds of the count that `evaluate` makes of the same ranked ballots, for a
    method with `shows_count`. For Phragmén, a round fills one seat: `scores` are then what each
    supporter would carry, the lowest being elected."""
    if not raw_ballots:
        return []
    if rule_key == "phragmen":
        return [
            CountRound(seat.totals, winners=[seat.elected], drawn=seat.drawn)
            for seat in phragmen.fill_by_draw(raw_ballots, candidates, (options or {}).get("k", 1),
                                              tie_break_order(candidates, seed))
        ]
    wballots, names = _prepare("ranking", raw_ballots, tie_break_order(candidates, seed))
    options = (options or {}) | {"rules": rules_version}
    eliminations = RULES[rule_key].build(wballots, set(names), options).eliminations_

    def real(level) -> list[str]:
        return sorted(names[alias] for alias in level)

    def drawn(elimination) -> bool:
        rule = elimination.rule_
        return rule_key in _ONE_BY_ONE and len(rule.candidates_) > 1 and len(rule.order_[-1]) > 1

    rounds: list[CountRound] = []
    for number, elimination in enumerate(eliminations):
        rule = elimination.rule_
        present = rule.candidates_
        if rule_key == "coombs" and rules_version >= 1:
            # The same test as in _RuleCoombsMajority
            firsts = _PLUR(options)(wballots, candidates=present).gross_scores_
            total = len(wballots)
            shared = Fraction(total - sum(firsts.values()), len(firsts))
            support = {c: Fraction(votes) + shared for c, votes in firsts.items()}
            winner = next((c for c, votes in support.items() if 2 * votes > total), None)
            if winner is not None:
                later = eliminations[number:]
                then = [level - {winner} for after in reversed(later)
                        for level in after.eliminated_order_]
                rounds.append(CountRound(
                    {names[c]: votes for c, votes in support.items()},
                    winners=[names[winner]], majority=True,
                    then=[real(level) for level in then if level],
                    then_drawn=any(map(drawn, later))))
                break
        sign = -1 if rule_key in LAST_PLACE_RULES else 1
        scores = {names[c]: sign * Fraction(x) for c, x in rule.gross_scores_.items()}
        count = CountRound(scores, [real(level) for level in elimination.eliminated_order_],
                           drawn=drawn(elimination))
        if rule_key not in _ONE_BY_ONE:
            count.average = sum(scores.values()) / len(scores)
        left = present - elimination.eliminated_
        if len(left) == 1:
            count.winners = real(left)
        elif not left:  # they are all tied
            count.winners, count.eliminated = count.eliminated[0], count.eliminated[1:]
        rounds.append(count)
        if count.winners:
            break
    return rounds


# ----------------------------------------------------------------------------
# Counting again without options that are no longer possible
# ----------------------------------------------------------------------------
def can_withdraw(rule_key: str) -> bool:
    """Tell whether a poll's ballots can be counted again without some of its options.

    Plurality and veto ballots say nothing about the other options, and the settings of
    k-Approval and custom points depend on the number of options."""
    return (RULES[rule_key].ballot not in ("single", "veto")
            and rule_key not in ("kapproval", "positional"))


def without_options(kind: str, data: Any, removed: set[str]) -> Any:
    """Return a stored ballot of a ranking, approval or grades without the removed options."""
    if kind == "ranking":
        levels = ([c for c in level if c not in removed] for level in data)
        return [level for level in levels if level]
    if kind == "grades":
        return {c: grade for c, grade in data.items() if c not in removed}
    return [c for c in data if c not in removed]


# ----------------------------------------------------------------------------
# The two options that suit the most people (issue #215, the Chamberlin-Courant rule)
# ----------------------------------------------------------------------------
def can_pair(rule_key: str, candidates: list[str]) -> bool:
    """Tell whether looking for two options makes sense. Plurality and veto ballots say too
    little, and with two options there is only one pair. In a full ranking of three options,
    every pair has one of the first two. A method with several winners already answers."""
    if rule_key == "phragmen":
        return False
    kind = RULES[rule_key].ballot
    return kind not in ("single", "veto") and len(candidates) > (3 if kind == "ranking" else 2)


def suitable_options(kind: str, data: Any) -> set[str]:
    """Return the options that suit the voter of a ballot: those approved, ranked first or
    second, or given the voter's best grade.

    An option is second if only one is ranked above it, so after two options tied for first,
    nothing is. The lowest grade given to every option suits nobody."""
    if kind == "ranking":
        suitable, above = set(), 0
        for level in data:
            if above > 1:
                break
            suitable.update(level)
            above += len(level)
        return suitable
    if kind == "grades":
        best = max(data.values(), default=0)
        return {c for c, grade in data.items() if grade == best > 0}
    return set(data)


@dataclass
class PairResult:
    voters: int                    # ballots counted
    suited: int                    # those that the best pairs suit
    pairs: list[tuple[str, str]]   # every pair that suits that many, in the poll's order
    every_pair: bool               # True if all pairs do equally well
    leading: tuple[str, str] | None = None  # first two of the ranking, if no tie hides them
    leading_suited: int = 0


def best_pairs(kind: str, raw_ballots: list, candidates: list[str], order: list[list[str]],
               rules_version: int = CURRENT_RULES) -> PairResult:
    """Find the pairs of options of which at least one suits the most voters.

    `order` is the ranking of the poll, to compare with its first two options."""
    if kind == "ranking" and rules_version < 1:
        raw_ballots = [assume_left_out(ballot) for ballot in raw_ballots]
    suitable = [suitable_options(kind, ballot) for ballot in raw_ballots]
    counts = {
        pair: sum(not options.isdisjoint(pair) for options in suitable)
        for pair in itertools.combinations(candidates, 2)
    }
    most = max(counts.values())
    pairs = [pair for pair, count in counts.items() if count == most]
    result = PairResult(len(raw_ballots), most, pairs, len(pairs) == len(counts))
    first = []
    for level in order:
        first += level
        if len(first) >= 2:
            break
    if len(first) == 2:
        result.leading = tuple(sorted(first, key=candidates.index))
        result.leading_suited = counts[result.leading]
    return result


def duels(option: str, rankings: list, candidates: list[str]) -> dict[str, tuple[int, int]]:
    """Compare an option with each of the others: how many ballots rank it higher, and lower.

    The rest rank both equal. Options left out of a ballot are tied for last."""
    better, worse = Counter(), Counter()
    for ranking in rankings:
        rank = {c: i for i, level in enumerate(ranking) for c in level}
        own = rank.get(option, len(ranking))
        for other in candidates:
            theirs = rank.get(other, len(ranking))
            better[other] += own < theirs
            worse[other] += own > theirs
    return {other: (better[other], worse[other]) for other in candidates if other != option}


def first_choices(raw_ballots: list, candidates: list[str],
                  rules_version: int = CURRENT_RULES) -> dict[str, Fraction]:
    """Votes of each option in the first round of irv and two_round. Unlike a simple count of
    first choices, this leaves out the ballots that these methods can't use (issue #196)."""
    if not raw_ballots:
        return dict.fromkeys(candidates, Fraction())
    wballots, names = _prepare("ranking", raw_ballots, sorted(candidates))
    rule = _PLUR({"rules": rules_version})(wballots, candidates=set(names))
    return {names[alias]: Fraction(votes) for alias, votes in rule.gross_scores_.items()}


# Extra rules that can be derived from *ranked* ballots in "compare" mode
_DERIVED = {
    "plurality": ("Plurality (top choice only)", lambda b, c, opt: _PLUR(opt)(
        b, candidates=c)),
    "veto": ("Veto (last choice only)", lambda b, c, opt: _SPLIT_VETO(
        b, candidates=c, tie_break=ASC)),
}


def breaks_ties_while_counting(rule_key: str) -> bool:
    return rule_key in _INTERNAL_TIE_RULES


def compare_rankings(raw_ballots: list, candidates: list[str],
                     seed: str | None = None,
                     rules_version: int = CURRENT_RULES, rule_key: str | None = None,
                     options: dict | None = None) -> dict[str, Outcome]:
    """Run every option-free rule on the same ranked ballots. Returns {label: Outcome}.

    `rule_key` and `options` are the poll's method and settings. They add that method if it
    needs settings, since it isn't option-free."""
    results: dict[str, Outcome] = {}
    if not raw_ballots:
        return results
    wballots, names = _prepare("ranking", raw_ballots, tie_break_order(candidates, seed))
    for key, (label, builder) in _DERIVED.items():
        results[label] = _run(
            key, lambda b, c, build=builder: build(b, c, {"rules": rules_version}), wballots, names
        )
    for key in COMPARABLE_ON_RANKINGS:
        results[RULES[key].label] = evaluate(key, "ranking", raw_ballots, candidates, seed=seed,
                                             rules_version=rules_version)
    if rule_key and RULES[rule_key].ballot == "ranking" and RULES[rule_key].needs:
        results[RULES[rule_key].label] = evaluate(
            rule_key, "ranking", raw_ballots, candidates, options, seed=seed,
            rules_version=rules_version)
    return results


# ----------------------------------------------------------------------------
# Candidate list validation (used when creating an election)
# ----------------------------------------------------------------------------
FORBIDDEN_CHARS = set(">=~")  # rankings use them
# `candidates` also refuses these: it separates options with commas
SETTING_FORBIDDEN_CHARS = FORBIDDEN_CHARS | set(":;,")


def parse_candidates(text: str, minimum: int = 2) -> list[str]:
    """Read the `candidates` setting: options separated by commas."""
    names = [n.strip() for n in text.split(",") if n.strip()]
    if not minimum <= len(names) <= 25:
        raise BallotError("Give between 2 and 25 options, separated by commas.")
    # A poll that collects options (minimum 0) has no form to suggest.
    return _unique_names(names, lambda name: _parse_setting_name(name, form_hint=minimum > 0))


def parse_option_lines(text: str, *, minimum: int = 2) -> list[str]:
    """Read options typed one per line, where commas, semicolons and colons are allowed."""
    names = [line.strip() for line in text.splitlines() if line.strip()]
    if not minimum <= len(names) <= 25:
        raise BallotError("Give between 2 and 25 options, one per line." if minimum
                          else "Give at most 25 options, one per line.")
    return _unique_names(names, parse_candidate_name)


def _unique_names(names: list[str], parse: Callable[[str], str]) -> list[str]:
    result, seen = [], set()
    for raw in names:
        name = parse(raw)
        if name_key(name) in seen:
            raise BallotError(f"**{_quote(name)}** is listed twice.")
        seen.add(name_key(name))
        result.append(name)
    return result


def _check_name(name: str) -> str:
    n = clean_name(name)
    if not n:
        raise BallotError("An option has no name.")
    if len(n) > 60:
        raise BallotError(f"“{_quote(n[:20])}…” is too long (max 60 characters).")
    if n.isdecimal():
        raise BallotError(f"“{_quote(n)}”: option names can't be purely numeric "
                          "(numbers are used as shortcuts when voting).")
    return n


def parse_candidate_name(name: str) -> str:
    """Validate one option name typed on its own line or suggested by a member."""
    n = _check_name(name)
    bad = FORBIDDEN_CHARS & set(n)
    if bad:
        raise BallotError(f"“{_quote(n)}” contains a character used for ranking ({' '.join(sorted(bad))}). "
                          "Options can't contain `> = ~`.")
    return n


def _parse_setting_name(name: str, *, form_hint: bool) -> str:
    """Validate one name of the `candidates` setting."""
    n = _check_name(name)
    bad = SETTING_FORBIDDEN_CHARS & set(n)
    if bad:
        raise BallotError(
            f"“{_quote(n)}” contains a character used for ranking ({' '.join(sorted(bad))}). "
            "Options can't contain `> = ~ : ; ,`."
            + (" For names with `: ; ,`, leave `candidates` out and type one option per line."
               if form_hint and not bad & FORBIDDEN_CHARS else "")
        )
    return n


# ----------------------------------------------------------------------------
# Help with choosing a method (issue #184): `/method choose` and the static guide of site/
# ----------------------------------------------------------------------------
# Each question: (key, text, French text, answers as (value, text, French text)).
# Discord allows 45 characters for a question.
QUESTIONS = (
    ("ballot", "What should people do?", "Que doivent faire les votants ?", (
        ("pick", "Pick one option", "Choisir une seule option"),
        ("tick", "Tick several options", "Cocher plusieurs options"),
        ("grade", "Grade every option", "Noter chaque option"),
        ("rank", "Rank the options", "Classer les options"),
        ("any", "No preference", "Peu importe"),
    )),
    ("priority", "What matters most?", "Qu'est-ce qui compte le plus ?", (
        ("easy", "Easy to explain", "Facile à expliquer"),
        ("avoid", "Avoid an option that many dislike", "Éviter une option que beaucoup rejettent"),
        ("duels", "Find the option that beats every other one",
         "Trouver l'option qui bat toutes les autres"),
    )),
    ("show", "Should anyone be able to redo the count?", "Chacun doit-il pouvoir refaire le calcul ?", (
        ("yes", "Yes, keep it simple", "Oui, il doit rester simple"),
        ("no", "No, it can be more complex", "Non, il peut être plus complexe"),
    )),
)


@dataclass(frozen=True)
class Advice:
    """One suggested method, with one reason for it and one drawback of it."""

    rule_key: str
    reason: str
    drawback: str
    reason_fr: str
    drawback_fr: str
    max_grade: int | None = None  # None: the method's default


# The drawback of both graded methods when the aim is to beat every other option
_NO_DUELS = ("It doesn't compare options two at a time, so another option may beat the winner "
             "head-to-head.")
_NO_DUELS_FR = ("Elle ne compare pas les options deux à deux : une autre option peut battre la "
                "gagnante en duel.")

# tests/unit/test_advice.py checks the claims made here on small polls.
_ADVICE = {
    # Pick one
    "plurality": Advice(
        "plurality",
        "Everyone already knows it: one vote each, and the most votes wins.",
        "Similar options split the votes, so an option that most people dislike can win.",
        "Tout le monde la connaît : une voix par personne, et le plus grand nombre de voix "
        "l'emporte.",
        "Des options proches se partagent les voix : une option que la plupart rejettent peut "
        "gagner."),
    "plurality_familiar": Advice(
        "plurality",
        "It is the familiar one-choice vote, if voting against something would feel odd.",
        "It does nothing to avoid a disliked option, which can win when the other votes are "
        "split.",
        "C'est le vote à un seul choix que tout le monde connaît, si voter contre semble étrange.",
        "Rien n'écarte une option rejetée : elle peut gagner si les autres voix sont "
        "dispersées."),
    "plurality_duels": Advice(
        "plurality",
        "With one choice each, it is the most familiar way to count.",
        "A one-choice ballot can't show which option beats the others head-to-head: ask people to "
        "rank for that.",
        "Avec un seul choix par personne, c'est la façon de compter la plus connue.",
        "Un seul choix ne dit pas quelle option bat les autres en duel : il faut pour cela faire "
        "classer."),
    "veto": Advice(
        "veto",
        "Everyone names the option they want least, so a widely disliked one collects many votes "
        "against it.",
        "An option that nobody really wants can win just because few people voted against it.",
        "Chacun désigne l'option dont il veut le moins : une option très rejetée réunit beaucoup "
        "de vetos.",
        "Une option que personne ne souhaite vraiment peut gagner parce que peu de gens votent "
        "contre."),
    "veto_duels": Advice(
        "veto",
        "If you would rather ask what people reject, it finds the option that the fewest reject.",
        "A vote against one option can't show which option beats the others head-to-head either.",
        "Si vous préférez demander ce qu'on rejette, elle trouve l'option la moins rejetée.",
        "Un vote contre une seule option ne dit pas non plus quelle option bat les autres en "
        "duel."),
    # Tick several
    "approval": Advice(
        "approval",
        "Tick all you like and the most ticks wins: similar options don't have to split the votes.",
        "Ticking a second option you like can make it beat your favourite.",
        "On coche ce qu'on veut et le plus de coches l'emporte : des options proches ne se "
        "partagent pas forcément les voix.",
        "Cocher une deuxième option qui vous plaît peut lui faire battre votre préférée."),
    "approval_accept": Advice(
        "approval",
        "The winner is the option that the most people say they can accept.",
        "A tick can't say whether someone loves an option or merely puts up with it.",
        "Gagne l'option que le plus de personnes disent pouvoir accepter.",
        "Une coche ne dit pas si l'on adore une option ou si on la tolère seulement."),
    "approval_duels": Advice(
        "approval",
        "If opinions really are just yes or no, no option beats the winner head-to-head.",
        "When people have finer preferences, a majority may prefer another option to the winner.",
        "Si les avis se résument vraiment à oui ou non, aucune option ne bat la gagnante en duel.",
        "Si les préférences sont plus fines, une majorité peut préférer une autre option à la "
        "gagnante."),
    "range_three": Advice(
        "range",
        "Each option gets 0, 1 or 2 (no, fine, great): every 0 pulls its average down, and the "
        "results show the averages.",
        "People have to type a grade for every option instead of ticking.",
        "Chaque option reçoit 0, 1 ou 2 (non, correct, super) : chaque 0 fait baisser sa moyenne, "
        "affichée dans les résultats.",
        "Il faut écrire une note pour chaque option au lieu de cocher.",
        max_grade=2),
    "range_three_duels": Advice(
        "range",
        "Grades of 0, 1 or 2 let people say which of two acceptable options they like more.",
        _NO_DUELS,
        "Des notes 0, 1 ou 2 permettent de dire laquelle de deux options acceptables on préfère.",
        _NO_DUELS_FR,
        max_grade=2),
    "majority_judgment_three": Advice(
        "majority_judgment",
        "With grades 0, 1 or 2, an option that more than half give 0 can't beat one that more "
        "than half give 1 or 2.",
        "With three grades, options often have the same median, and how they are then separated "
        "is hard to explain.",
        "Avec les notes 0, 1 ou 2, une option notée 0 par plus de la moitié ne peut pas battre une "
        "option notée 1 ou 2 par plus de la moitié.",
        "Avec trois notes, les médianes sont souvent égales, et la façon de départager est "
        "difficile à expliquer.",
        max_grade=2),
    # Grade
    "range": Advice(
        "range",
        "Like marks at school: the best average wins, and the results show every average.",
        "Voters who only give the highest and lowest grades weigh more than those who use the "
        "ones between.",
        "Comme des notes à l'école : la meilleure moyenne gagne, et les résultats affichent "
        "chaque moyenne.",
        "Ceux qui ne donnent que les notes extrêmes pèsent plus que ceux qui nuancent."),
    "range_avoid": Advice(
        "range",
        "Every low grade pulls an option's average down, even when most people like it.",
        "A few voters giving the lowest grade on purpose can sink an option.",
        "Chaque mauvaise note fait baisser la moyenne d'une option, même si la plupart "
        "l'apprécient.",
        "Quelques votants qui donnent exprès la note la plus basse peuvent couler une option."),
    "range_duels": Advice(
        "range",
        "The best average grade wins, so how much people like each option counts.",
        _NO_DUELS,
        "La meilleure moyenne gagne : l'intensité des préférences compte.",
        _NO_DUELS_FR),
    "majority_judgment": Advice(
        "majority_judgment",
        "The middle grade (median) decides, so pushing your grades to the extremes often changes "
        "nothing.",
        "How options with the same median are separated is hard to explain.",
        "La note du milieu (médiane) décide : pousser ses notes aux extrêmes ne change souvent "
        "rien.",
        "La façon de départager les options de même médiane est difficile à expliquer."),
    "majority_judgment_avoid": Advice(
        "majority_judgment",
        "An option that more than half grade low can't beat one that more than half grade higher.",
        "A strong dislike shared by less than half of the voters may make no difference.",
        "Une option mal notée par plus de la moitié ne peut pas battre une option mieux notée par "
        "plus de la moitié.",
        "Un fort rejet partagé par moins de la moitié des votants peut ne rien changer."),
    "majority_judgment_duels": Advice(
        "majority_judgment",
        "The grade that a majority reaches decides, so exaggerating your grades often changes "
        "nothing.",
        _NO_DUELS,
        "La note qu'atteint une majorité décide : exagérer ses notes ne change souvent rien.",
        _NO_DUELS_FR),
    # Rank
    "two_round": Advice(
        "two_round",
        "The two options with the most first choices face off, and the results show the votes of "
        "both rounds.",
        "An option that beats each of the others head-to-head can miss the second round.",
        "Les deux options les plus souvent placées en tête s'affrontent, et les résultats "
        "affichent les voix des deux tours.",
        "Une option qui bat chacune des autres en duel peut manquer le second tour."),
    "irv": Advice(
        "irv",
        "One rule, repeated: drop the option with the fewest first choices, and its ballots move "
        "to their next choice.",
        "An option that beats each of the others head-to-head can be eliminated.",
        "Une seule règle, répétée : on élimine l'option la moins souvent en tête, et ses "
        "bulletins passent au choix suivant.",
        "Une option qui bat chacune des autres en duel peut être éliminée."),
    "borda": Advice(
        "borda",
        "Each place on a ballot is worth points, and the results show each option's total.",
        "An option that more than half of the voters rank first can still lose.",
        "Chaque place sur un bulletin vaut des points, et les résultats affichent le total de "
        "chaque option.",
        "Une option classée première par plus de la moitié des votants peut quand même perdre."),
    "borda_avoid": Advice(
        "borda",
        "Every place counts, so each low place costs an option points, and the results show the "
        "totals.",
        "Ranking a strong rival last on purpose can change the winner.",
        "Chaque place compte : être mal classé coûte des points, et les résultats affichent les "
        "totaux.",
        "Classer exprès en dernier un rival sérieux peut changer le gagnant."),
    "coombs": Advice(
        "coombs",
        "It drops the option that the most voters rank last, until one has a majority of first "
        "choices.",
        "Ranking a strong rival last on purpose can get it eliminated.",
        "On élimine l'option la plus souvent classée dernière, jusqu'à ce qu'une option ait la "
        "majorité des premiers choix.",
        "Classer exprès en dernier un rival sérieux peut le faire éliminer."),
    "copeland": Advice(
        "copeland",
        "One point per head-to-head win, shown in the results, and an option that beats every "
        "other one wins.",
        "It can easily end in a tie, for example when A beats B, B beats C and C beats A.",
        "Un point par duel gagné, affiché dans les résultats, et une option qui bat toutes les "
        "autres l'emporte.",
        "Une égalité arrive facilement, par exemple quand A bat B, B bat C et C bat A."),
    "maximin": Advice(
        "maximin",
        "Each option is judged by its worst duel, shown in the results, and one that beats every "
        "other one wins.",
        "When no option beats all the others, it can elect one that loses every duel.",
        "Chaque option est jugée sur son pire duel, affiché dans les résultats, et une option qui "
        "bat toutes les autres l'emporte.",
        "Si aucune option ne bat toutes les autres, elle peut élire une option qui perd tous ses "
        "duels."),
    "schulze": Advice(
        "schulze",
        "An option that beats every other one head-to-head wins, and adding near-copies of an "
        "option doesn't upset the result.",
        "When duels go in a circle, the way it picks a winner is hard to explain.",
        "Une option qui bat toutes les autres en duel l'emporte, et ajouter des quasi-doublons "
        "ne bouscule pas le résultat.",
        "Quand les duels tournent en rond, sa façon de désigner le gagnant est difficile à "
        "expliquer."),
    "ranked_pairs": Advice(
        "ranked_pairs",
        "It keeps the strongest duel results first, and an option that beats every other one "
        "wins.",
        "The results don't show the duels, so people can't follow the count there.",
        "Les résultats de duels les plus nets sont retenus d'abord, et une option qui bat toutes "
        "les autres l'emporte.",
        "Les résultats n'affichent pas les duels : on ne peut pas y suivre le comptage."),
}

# (ballot, priority) -> (suggestion, alternative) for a count anyone can redo, then for a more complex one.
# A single pair means that the last answer changes nothing.
_SUGGESTIONS = {
    ("pick", "easy"): [("plurality", "veto")],
    ("pick", "avoid"): [("veto", "plurality_familiar")],
    ("pick", "duels"): [("plurality_duels", "veto_duels")],
    ("tick", "easy"): [("approval", "range_three")],
    ("tick", "avoid"): [("approval_accept", "range_three"),
                        ("approval_accept", "majority_judgment_three")],
    ("tick", "duels"): [("approval_duels", "range_three_duels")],
    ("grade", "easy"): [("range", "majority_judgment")],
    ("grade", "avoid"): [("range_avoid", "majority_judgment_avoid"),
                         ("majority_judgment_avoid", "range_avoid")],
    ("grade", "duels"): [("range_duels", "majority_judgment_duels"),
                         ("majority_judgment_duels", "range_duels")],
    ("rank", "easy"): [("two_round", "borda"), ("irv", "two_round")],
    ("rank", "avoid"): [("borda_avoid", "coombs"), ("coombs", "borda_avoid")],
    ("rank", "duels"): [("copeland", "maximin"), ("schulze", "ranked_pairs")],
    ("any", "easy"): [("approval", "plurality")],
    ("any", "avoid"): [("range_avoid", "approval_accept"),
                       ("majority_judgment_avoid", "approval_accept")],
    ("any", "duels"): [("copeland", "maximin"), ("schulze", "ranked_pairs")],
}


def suggest_methods(ballot: str, priority: str, show: str) -> tuple[Advice, Advice]:
    """Return the suggestion and the alternative for answers to QUESTIONS."""
    pairs = _SUGGESTIONS[ballot, priority]
    first, second = pairs[0 if show == "yes" else -1]
    return _ADVICE[first], _ADVICE[second]


# What to write for a setting that a method needs, in the command to copy
_EXAMPLE_SETTINGS = {"k": "2", "points": "5,3,1"}


def rule_choice_name(spec: RuleSpec) -> str:
    """The name of a method in the list of `/election create`."""
    return f"{spec.label_fr} / {spec.label}"[:100]


def create_command(advice: Advice, language: str = "en") -> str:
    """Write an `/election create` command, with a title and options to replace."""
    spec = RULES[advice.rule_key]
    title = "Mon sondage" if language == "fr" else "My poll"
    parts = ["/election create", f"title:{title}", f"rule:{rule_choice_name(spec)}",
             "candidates:Option A, Option B, Option C"]
    parts += [f"{name}:{_EXAMPLE_SETTINGS[name]}" for name in spec.needs if name in _EXAMPLE_SETTINGS]
    if advice.max_grade is not None:
        parts.append(f"max_grade:{advice.max_grade}")
    return " ".join(parts)
