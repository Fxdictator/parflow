"""Golf score and settlement rules with integer MMK ledger amounts."""
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
from itertools import combinations
from typing import Mapping


@dataclass(frozen=True)
class Hole:
    par: int
    is_give_2: bool = False
    is_give_4: bool = False


@dataclass(frozen=True)
class Prop:
    seller: int
    start: int
    end: int
    tier: str
    target: int
    birdie_twice: bool


@dataclass(frozen=True)
class Amendment:
    effective_from: int
    birdie_twice: bool
    odds: Decimal


@dataclass(frozen=True)
class PropEntry:
    buyer: int
    stake: int
    comparison: str
    odds: Decimal
    amendment: Amendment | None = None


@dataclass(frozen=True)
class TeamBet:
    start: int
    end: int
    team_a: tuple[int, ...]
    team_b: tuple[int, ...]
    stake: int


@dataclass(frozen=True)
class PvPBet:
    a: int
    b: int
    stake: int
    give_mode: str = "NONE"
    receiver: int | None = None
    start: int = 1
    end: int = 18


Scores = Mapping[tuple[int, int], int]


def payout(stake: int, odds: Decimal) -> int:
    return int((stake * odds).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def beats_target(points: int, target: int, comparison: str) -> bool:
    if comparison == "STRICTLY_GREATER":
        return points > target
    if comparison == "AT_LEAST":
        return points >= target
    raise ValueError("Unknown prop comparison")


def prop_holes(prop: Prop, entry: PropEntry, holes: Mapping[int, Hole], scores: Scores):
    """Yield the strokes and qualifying points under this buyer's agreed terms."""
    for number in range(prop.start, prop.end + 1):
        par = holes[number].par
        strokes = scores.get((prop.seller, number))
        twice = prop.birdie_twice
        if entry.amendment and number >= entry.amendment.effective_from:
            twice = entry.amendment.birdie_twice
        if prop.tier == "PAR":
            ceiling = 2 if twice else 1
            points = 0 if strokes is None else ceiling if strokes < par else int(strokes == par)
        elif prop.tier in {"BIRDIE", "BOGEY"}:
            ceiling = 1
            threshold = par - 1 if prop.tier == "BIRDIE" else par + 1
            points = int(strokes is not None and strokes <= threshold)
        else:
            raise ValueError("Unknown prop tier")
        yield {"hole": number, "par": par, "strokes": strokes, "points": points,
               "maximum": ceiling, "birdie_twice": prop.tier == "PAR" and twice}


def prop_progress(prop: Prop, entry: PropEntry, holes: Mapping[int, Hole], scores: Scores):
    earned = remaining_ceiling = missing = 0
    for row in prop_holes(prop, entry, holes, scores):
        earned += row["points"]
        if row["strokes"] is None:
            missing += 1
            remaining_ceiling += row["maximum"]
    return earned, earned + remaining_ceiling, missing


def prop_net(prop: Prop, entry: PropEntry, holes: Mapping[int, Hole], scores: Scores) -> int:
    earned, ceiling, _ = prop_progress(prop, entry, holes, scores)
    amount = payout(entry.stake, entry.amendment.odds if entry.amendment else entry.odds)
    if beats_target(earned, prop.target, entry.comparison):
        return amount
    if not beats_target(ceiling, prop.target, entry.comparison):
        return -amount
    return 0


def best_stroke(players, scores: Scores, hole: int) -> int | None:
    strokes = [scores.get((player, hole)) for player in players]
    return min(strokes) if strokes and None not in strokes else None


def compare_strokes(a: int | None, b: int | None) -> int | None:
    if a is None or b is None:
        return None
    return int(a < b) - int(b < a)


def team_outcome(bet: TeamBet, scores: Scores, hole: int) -> int | None:
    """Return 1 for A, -1 for B, 0 for a push, or None for incomplete scores."""
    return compare_strokes(best_stroke(bet.team_a, scores, hole), best_stroke(bet.team_b, scores, hole))


def team_hole_net(bet: TeamBet, scores: Scores, hole: int) -> dict[int, int]:
    outcome = team_outcome(bet, scores, hole)
    if not outcome:
        return {}
    winners, losers = (bet.team_a, bet.team_b) if outcome > 0 else (bet.team_b, bet.team_a)
    share, remainder = divmod(len(losers) * bet.stake, len(winners))
    return {**{player: share + int(index < remainder) for index, player in enumerate(winners)},
            **dict.fromkeys(losers, -bet.stake)}


def team_net(bet: TeamBet, scores: Scores) -> dict[int, int]:
    result = dict.fromkeys((*bet.team_a, *bet.team_b), 0)
    for hole in range(bet.start, bet.end + 1):
        for player, amount in team_hole_net(bet, scores, hole).items():
            result[player] += amount
    return result


def pvp_strokes(bet: PvPBet, course_hole: Hole, scores: Scores, number: int) -> tuple[int | None, int | None]:
    a, b = scores.get((bet.a, number)), scores.get((bet.b, number))
    give = (bet.give_mode == "GIVE_2" and course_hole.is_give_2) or (
        bet.give_mode == "GIVE_4" and course_hole.is_give_4)
    return (None if a is None else a - int(give and bet.receiver == bet.a),
            None if b is None else b - int(give and bet.receiver == bet.b))


def pvp_outcome(bet: PvPBet, course_hole: Hole, scores: Scores, number: int) -> int | None:
    return compare_strokes(*pvp_strokes(bet, course_hole, scores, number))


def pvp_net(bet: PvPBet, holes: Mapping[int, Hole], scores: Scores) -> int:
    return bet.stake * sum(
        pvp_outcome(bet, holes[number], scores, number) or 0
        for number in holes if bet.start <= number <= bet.end
    )


def _ids(mask):
    while mask:
        lowest = mask & -mask
        yield lowest.bit_length() - 1
        mask ^= lowest


def _partition_without_pairs(amounts):
    """Partition nonzero balances after isolating all equal-and-opposite pairs."""
    if not amounts:
        return ()
    all_players = (1 << len(amounts)) - 1
    left_half = (1 << (len(amounts) // 2)) - 1
    positives = sum(1 << i for i, amount in enumerate(amounts) if amount > 0)
    negatives = all_players ^ positives

    def subsets(mask, size):
        for players in combinations(_ids(mask), size):
            yield sum(amounts[i] for i in players), sum(1 << i for i in players)

    def balanced_groups(mask, size):
        # Join subsets from two halves by opposite sums. No score or money
        # precision is lost, and no subset larger than a half is materialized.
        left, right = mask & left_half, mask & ~left_half
        for count in range(max(0, size - right.bit_count()), min(size, left.bit_count()) + 1):
            opposite = defaultdict(list)
            for total, subset in subsets(left, count):
                opposite[-total].append(subset)
            for total, subset in subsets(right, size - count):
                for candidate in opposite.get(total, ()):
                    yield candidate | subset

    @lru_cache(maxsize=3)
    def small_groups(size):
        return tuple(balanced_groups(all_players, size))

    @lru_cache(maxsize=40_000)
    def feasible(mask, target):
        if target == 1:
            return (mask,)
        size = mask.bit_count()
        if size < 3 * target or (mask & positives).bit_count() < target or (mask & negatives).bit_count() < target:
            return None
        # If there are too few players for four per group, at least this many
        # disjoint triples must exist. The union bounds how many can be disjoint.
        needed_triples = 4 * target - size
        if needed_triples > 0:
            union = 0
            for group in small_groups(3):
                if group & mask == group:
                    union |= group
            if union.bit_count() < 3 * needed_triples:
                return None
        # A feasible partition has a smallest group of at most size // target.
        for length in range(3, size // target + 1):
            if length <= 5:
                candidates = (group for group in small_groups(length) if group & mask == group)
            else:
                candidates = balanced_groups(mask, length)
            for group in candidates:
                rest = feasible(mask ^ group, target - 1)
                if rest is not None:
                    return (group, *rest)
        return None

    upper = min(len(amounts) // 3, positives.bit_count(), negatives.bit_count())
    for target in range(upper, 0, -1):
        result = feasible(all_players, target)
        if result is not None:
            feasible.cache_clear()
            small_groups.cache_clear()
            return result
    raise AssertionError("The remaining nonzero balances must form a zero-sum group")


def minimum_transfers(balances: Mapping[int, int]) -> list[dict]:
    """Maximize zero-sum groups, then pay directly within each group."""
    if sum(balances.values()):
        raise ValueError("The settlement ledger must balance to zero")

    by_amount = defaultdict(list)
    groups = []
    for player, amount in sorted(balances.items()):
        if not amount:
            continue
        if by_amount[-amount]:
            # Isolating an opposite pair never reduces the maximum group count.
            groups.append((by_amount[-amount].pop(), player))
        else:
            by_amount[amount].append(player)
    remaining = sorted(player for players in by_amount.values() for player in players)
    groups.extend(tuple(remaining[i] for i in _ids(mask))
                  for mask in _partition_without_pairs(tuple(balances[player] for player in remaining)))

    transfers = []
    for group in groups:
        debtors = [[p, -balances[p]] for p in sorted(group) if balances[p] < 0]
        creditors = [[p, balances[p]] for p in sorted(group) if balances[p] > 0]
        i = j = 0
        while i < len(debtors) and j < len(creditors):
            source, debt = debtors[i]
            target, credit = creditors[j]
            amount = min(debt, credit)
            transfers.append({"from_player": source, "to_player": target, "amount_mmk": amount})
            debtors[i][1] -= amount
            creditors[j][1] -= amount
            i += debt == amount
            j += credit == amount
    expected = sum(len(group) - 1 for group in groups)
    if len(transfers) != expected:
        raise AssertionError("Transfer count does not match the optimum")
    return transfers
