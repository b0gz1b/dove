import collections
import random
import sys

import voting as v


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


def main(seeds=(1, 2), trials=300):
    errs = collections.Counter()
    runs = collections.Counter()
    cand_set_failures = []

    for seed in seeds:
        random.seed(seed)
        seed_str = str(seed)
        for rules_version in range(v.CURRENT_RULES + 1):
            for _ in range(trials):
                n = random.randint(2, 6)
                cands = [chr(65 + i) for i in range(n)]
                cset = set(cands)
                nv = random.randint(1, 9)
                for key, spec in v.RULES.items():
                    k = spec.ballot
                    if k in ("single", "veto"):
                        bs = [random.choice(cands) for _ in range(nv)]
                    elif k == "approval":
                        bs = [random.sample(cands, random.randint(0, n)) for _ in range(nv)]
                    elif k == "grades":
                        bs = [{c: random.randint(0, 10) for c in cands} for _ in range(nv)]
                    else:
                        bs = [rand_ranking(cands, spec.strict_only) for _ in range(nv)]
                    opt = {"k": min(2, n), "points": [3, 2, 1][:n], "max_grade": 10}
                    o = v.evaluate(key, k, bs, cands, opt, seed=seed_str, rules_version=rules_version)
                    o2 = v.evaluate(key, k, bs, cands, opt, seed=seed_str, rules_version=rules_version)
                    runs[key] += 1
                    if o.error:
                        errs[(key, o.error[:90])] += 1
                        continue
                    if (o.winners, o.order, o.scores) != (o2.winners, o2.order, o2.scores):
                        errs[(key, "non-deterministic result")] += 1
                        continue
                    if not o.winners or any(w not in cset for w in o.winners):
                        cand_set_failures.append((key, rules_version, "bad winners", o.winners, cands))
                        errs[(key, "winners not subset of candidates")] += 1
                        continue
                    if o.order:
                        flat = [item for level in o.order for item in level]
                        if len(flat) != len(cands) or set(flat) != cset:
                            cand_set_failures.append((key, rules_version, "bad order", o.order, cands))
                            errs[(key, "ranking must contain every candidate once")] += 1

    for (k, e), c in sorted(errs.items()):
        print(f"{c:4d}  {k}: {e}")
    bad_rules = sorted({k for k, _ in errs})
    print(f"runs={sum(runs.values())} rules_with_errors={bad_rules}")
    return 1 if bad_rules or cand_set_failures else 0


if __name__ == "__main__":
    sys.exit(main())
