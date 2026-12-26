"""Count random polls with every method, and stop with an error if any result is wrong."""

import collections
import random
import sys

import voting as v

PARTS = ["Dune", "Part Two", "2", "5", "the Good", "Ugly"]


def rand_ranking(cands, strict):
    c = cands[:]
    random.shuffle(c)
    if random.random() < 0.3 and not strict:
        c = c[: random.randint(1, len(c))]  # partial
    levels = []
    for x in c:
        if levels and not strict and random.random() < 0.3:
            levels[-1].append(x)
        else:
            levels.append([x])
    seen = {x for level in levels for x in level}
    rest = [x for x in cands if x not in seen]
    if rest:
        levels.append(rest) if not strict else levels.extend([[r] for r in rest])
    return levels


def rand_ballot(cands, spec):
    if spec.ballot in ("single", "veto"):
        return random.choice(cands)
    if spec.ballot == "approval":
        return random.sample(cands, random.randint(0, len(cands)))
    if spec.ballot == "grades":
        return {c: random.randint(0, 10) for c in cands}
    return rand_ranking(cands, spec.strict_only)


def problem_with(o, cands):
    """Say what is wrong with a result, or return None."""
    if o.error:
        return o.error[:90]
    if o.seats:
        named = o.seats.elected + o.seats.tied
        if len(o.seats.elected) + len(o.seats.drawn) + o.seats.empty != o.seats.count:
            return "the seats are not all accounted for"
        if o.winners != o.seats.elected or len(set(named)) != len(named):
            return "an option is elected twice, or is both elected and tied"
    elif not o.winners or len(set(o.winners)) != len(o.winners) or not set(o.winners) <= set(cands):
        return "the winners are not options of the poll"
    if sorted(c for level in o.order for c in level) != sorted(cands):
        return "the ranking doesn't have every option once"
    return None


def check_counts(trials):
    """Return how many times each (method, rules version, problem) came up."""
    problems = collections.Counter()
    for trial in range(trials):
        n = random.randint(2, 6)
        cands = [chr(65 + i) for i in range(n)]
        nv = random.randint(1, 9)
        opt = {"k": min(2, n), "points": [3, 2, 1][:n], "max_grade": 10}
        seed = f"{random.getrandbits(64):016x}"
        for key, spec in v.RULES.items():
            bs = [rand_ballot(cands, spec) for _ in range(nv)]
            for version in range(v.CURRENT_RULES + 1):
                first, again = (
                    v.evaluate(key, spec.ballot, bs, cands, opt, seed, version) for _ in range(2)
                )
                problem = problem_with(first, cands)
                if problem is None and first != again:
                    problem = "counting twice gave two results"
                if problem:
                    problems[key, version, problem] += 1
    return problems


def check_typed_ballots(trials):
    """Ballots typed as text give the right options, whatever punctuation their names have."""
    for trial in range(trials):
        names = {}
        while len(names) < random.randint(2, 6):
            name = random.choice(PARTS)
            for _ in range(random.randint(0, 2)):
                name += random.choice([": ", ", ", "; ", " "]) + random.choice(PARTS)
            if not name.isdecimal():
                names[v.name_key(name)] = name
        cands = list(names.values())
        grades = {c: random.randint(0, 10) for c in cands}
        lines = "\n".join(f"{c}{random.choice([': ', ' : ', ' = '])}{g}" for c, g in grades.items())
        assert v.parse_grades(lines, cands, 10) == grades, (cands, lines)
        order = random.sample(cands, len(cands))
        assert v.parse_ranking(" > ".join(order), cands) == [[c] for c in order], order


def main(trials=75, typed_trials=500):
    random.seed(1)  # the same polls each time, so that a failure can be reproduced
    problems = check_counts(trials)
    check_typed_ballots(typed_trials)
    for (key, version, problem), count in sorted(problems.items()):
        print(f"{count:4d}  {key} (rules version {version}): {problem}")
    print("done; methods with problems:", sorted({key for key, _, _ in problems}))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
