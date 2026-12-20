"""Which invoices go to which month: as many months as possible reach their amount, earliest first, and together they
go over it by as little as possible. Amounts are whole cents."""

from __future__ import annotations

Item = tuple[str, int]  # id, cents; oldest first

BUDGET = 400  # subset searches before settling for the best found


def subsets(items: list[Item], need: int, keep: int) -> list[list[Item]]:
    """One subset for each of the `keep` smallest sums that reach `need`; among equal sums, the oldest invoices."""
    reach = [1]  # reach[i]: bit s set when the first i items can sum to s
    limit = (1 << (need + max((c for _, c in items), default=0) + 1)) - 1
    for _, c in items:
        reach.append((reach[-1] | reach[-1] << c) & limit)
    over, out = reach[-1] >> need, []
    while over and len(out) < keep:
        low = over & -over
        over ^= low
        s, chosen = need + low.bit_length() - 1, []
        for i in range(len(items), 0, -1):
            if not reach[i - 1] >> s & 1:
                chosen.append(items[i - 1])
                s -= items[i - 1][1]
        out.append(chosen[::-1])
    return out


def least(items: list[Item], need: int) -> list[Item]:
    """The subset that goes over `need` by the least; empty when all together fall short."""
    return (subsets(items, need, 1) or [[]])[0]


def plan(items: list[Item], needs: list[int]) -> list[list[Item]]:
    """The invoices for each month, none for one that can't reach its amount: the longest run of first months that all
    can, then whichever later ones the rest still covers."""
    out = _first(items, needs)
    used = {x for chosen in out for x, _ in chosen}
    rest = [x for x in items if x[0] not in used]
    for need in needs[len(out):]:
        out.append(chosen := least(rest, need))
        rest = [x for x in rest if x not in chosen]
    return out


def _first(items: list[Item], needs: list[int]) -> list[list[Item]]:
    for n in range(len(needs), 0, -1):
        if sum(c for _, c in items) < sum(needs[:n]):
            continue
        if found := _cover(items, needs[:n]):
            return found
    return []


def _cover(items: list[Item], needs: list[int]) -> list[list[Item]] | None:
    best: list[tuple[int, list[list[Item]]]] = []
    left = [BUDGET]
    floor = sum(needs)

    def go(pool: list[Item], i: int, spent: int, done: list[list[Item]]) -> None:
        if i == len(needs):
            if not best or spent < best[0][0]:
                best[:] = [(spent, list(done))]
            return
        rest = sum(needs[i:])
        if left[0] <= 0 or sum(c for _, c in pool) < rest or best and (best[0][0] == floor or spent + rest >= best[0][0]):
            return
        left[0] -= 1
        tried: set[frozenset] = set()
        keep = 1 if i == len(needs) - 1 else 6
        # the same sums made of small or of large invoices leave different ones for the months after
        for order in (pool, sorted(pool, key=lambda x: x[1]), sorted(pool, key=lambda x: -x[1])):
            for chosen in subsets(order, needs[i], keep):
                ids = frozenset(x for x, _ in chosen)
                if ids not in tried:
                    tried.add(ids)
                    go([x for x in pool if x[0] not in ids], i + 1, spent + sum(c for _, c in chosen), [*done, chosen])
            if keep == 1:
                break

    go(items, 0, 0, [])
    return best[0][1] if best else _spread(items, needs)


def _spread(items: list[Item], needs: list[int]) -> list[list[Item]] | None:
    """Largest first into the month lacking most, then each month gives back what it can spare."""
    bins: list[list[Item]] = [[] for _ in needs]
    lack = list(needs)
    for x in sorted(items, key=lambda x: -x[1]):
        i = max(range(len(needs)), key=lambda i: lack[i])
        if lack[i] <= 0:
            break
        bins[i].append(x)
        lack[i] -= x[1]
    if max(lack) > 0:
        return None
    for i, b in enumerate(bins):
        for x in sorted(b, key=lambda x: -x[1]):
            if lack[i] + x[1] <= 0:
                b.remove(x)
                lack[i] += x[1]
    return bins
