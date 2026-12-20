import random
import time
from itertools import product

from reimb import cover


def best(items, needs):
    """Brute force: (months in a row from the first that can all be covered, the least they take)."""
    out = (0, 0)
    for put in product(range(len(needs) + 1), repeat=len(items)):
        sums = [0] * (len(needs) + 1)
        for (_, c), b in zip(items, put):
            sums[b] += c
        n = next((i for i, need in enumerate(needs) if sums[i] < need), len(needs))
        used = sum(sums[:len(needs)])
        if n and not any(sums[n:len(needs)]) and (n > out[0] or n == out[0] and used < out[1]):
            out = (n, used)
    return out


def test_as_good_as_brute_force():
    rng = random.Random(7)
    greedy_lost = 0
    for _ in range(150):
        items = [(str(i), rng.randint(1, 12)) for i in range(rng.randint(3, 8))]
        needs = [rng.randint(5, 14), 12, 12][:rng.randint(1, 3)]
        got = cover._first(items, needs)
        assert (len(got), sum(c for m in got for _, c in m)) == best(items, needs), (items, needs)
        assert len({x for m in got for x, _ in m}) == sum(map(len, got))
        assert all(sum(c for _, c in m) >= n for m, n in zip(got, needs))
        pool, n, used = list(items), 0, 0  # each month the least on its own, as the earlier tool did
        for need in needs:
            if not (m := cover.least(pool, need)):
                break
            pool, n, used = [x for x in pool if x not in m], n + 1, used + sum(c for _, c in m)
        greedy_lost += (-n, used) > (-len(got), sum(c for m in got for _, c in m))
    assert greedy_lost


def test_oldest_first_among_equals_and_nothing_when_short():
    assert cover.least([("a", 5), ("b", 5), ("c", 5)], 10) == [("a", 5), ("b", 5)]
    assert cover.least([("a", 5)], 10) == [] and cover.plan([("a", 5)], [10, 4]) == [[], [("a", 5)]]


def test_many_invoices_stay_quick():
    rng = random.Random(1)
    items = [(str(i), rng.choice([600, 1000, 2850, 6998, 20000, 35016])) for i in range(150)]
    t = time.time()
    got = cover.plan(items, [120000] * 8)
    assert time.time() - t < 10 and sum(1 for m in got if m) == min(8, sum(c for _, c in items) // 120000)
