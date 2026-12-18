import random
import collections
import voting as v

random.seed(1)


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


errs = collections.Counter()
runs = collections.Counter()
for trial in range(300):
    n = random.randint(2, 6)
    cands = [chr(65 + i) for i in range(n)]
    nv = random.randint(1, 9)
    for key, spec in v.RULES.items():
        k = spec.ballot
        if k == "single":
            bs = [random.choice(cands) for _ in range(nv)]
        elif k == "veto":
            bs = [random.choice(cands) for _ in range(nv)]
        elif k == "approval":
            bs = [random.sample(cands, random.randint(0, n)) for _ in range(nv)]
        elif k == "grades":
            bs = [{c: random.randint(0, 10) for c in cands} for _ in range(nv)]
        else:
            bs = [rand_ranking(cands, spec.strict_only) for _ in range(nv)]
        opt = {"k": min(2, n), "points": [3, 2, 1][:n], "max_grade": 10}
        o = v.evaluate(key, k, bs, cands, opt)
        runs[key] += 1
        if o.error:
            errs[(key, o.error[:90])] += 1
        else:
            assert o.winners, (key, bs)
for (k, e), c in sorted(errs.items()):
    print(f"{c:4d}  {k}: {e}")
print("done; rules with errors:", sorted({k for k, _ in errs}))
