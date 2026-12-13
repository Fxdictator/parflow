from collections import Counter
from decimal import Decimal
from functools import cache
from random import Random

import pytest

from app.betting_engine import (
    Amendment, Hole, Prop, PropEntry, PvPBet, TeamBet, minimum_transfers, payout, prop_net,
    prop_progress, pvp_net, team_net,
)


def test_prop_comparisons_amendment_and_symmetric_rounding():
    holes = {hole: Hole(4) for hole in range(1, 5)}
    scores = {(1, 1): 3, (1, 2): 4, (1, 3): 3, (1, 4): 6}
    prop = Prop(1, 1, 4, "PAR", 3, False)
    plain = PropEntry(2, 1001, "AT_LEAST", Decimal("1.25"))
    strict = PropEntry(3, 1001, "STRICTLY_GREATER", Decimal("1.25"))
    amended = PropEntry(4, 1001, "STRICTLY_GREATER", Decimal("1"),
                        Amendment(3, True, Decimal("1.5")))
    assert payout(1001, Decimal("1.5")) == 1502
    assert prop_net(prop, plain, holes, scores) == 1251
    assert prop_net(prop, strict, holes, scores) == -1251
    assert prop_net(prop, amended, holes, scores) == 1502
    assert prop_progress(prop, amended, holes, {(1, 1): 3, (1, 2): 6}) == (1, 5, 2)
    assert prop_progress(Prop(1, 2, 4, "BOGEY", 2, False), plain, holes, scores) == (2, 2, 0)
    assert prop_progress(Prop(1, 1, 4, "BIRDIE", 2, False), plain, holes, scores) == (2, 2, 0)


def test_team_remainders_and_pvp_gives():
    bet = TeamBet(1, 2, (3, 1, 2), (4, 5), 100)
    scores = {(p, hole): (3 if hole == 1 and p == 1 else 4)
              for p in range(1, 6) for hole in (1, 2)}
    assert team_net(bet, scores) == {3: 67, 1: 67, 2: 66, 4: -100, 5: -100}
    holes = {1: Hole(4, False, True), 2: Hole(4, True, True), 3: Hole(4)}
    scores[(1, 3)], scores[(2, 3)] = 5, 4
    assert pvp_net(PvPBet(1, 2, 50, "NONE"), holes, scores) == 0
    assert pvp_net(PvPBet(1, 2, 50, "GIVE_2", 2), holes, scores) == -50
    # Hole 1 becomes a push and hole 2 becomes a loss when the wider Give 4 applies.
    assert pvp_net(PvPBet(1, 2, 50, "GIVE_4", 2), holes, scores) == -100


def test_exact_solver_against_independent_partition_search():
    random = Random(71)

    def brute(amounts):
        @cache
        def partition(mask):
            if not mask:
                return 0
            first = mask & -mask
            group = mask
            best = 1
            while group:
                if group & first and not sum(amount for i, amount in enumerate(amounts) if group & (1 << i)):
                    best = max(best, 1 + partition(mask ^ group))
                group = (group - 1) & mask
            return best

        return len(amounts) - partition((1 << len(amounts)) - 1)

    for _ in range(90):
        amounts = [random.randint(-17, 17) for _ in range(8)]
        amounts.append(-sum(amounts))
        amounts = [amount for amount in amounts if amount]
        balances = dict(enumerate(amounts))
        transfers = minimum_transfers(balances)
        assert len(transfers) == brute(tuple(amounts))
        movement = Counter()
        for transfer in transfers:
            source, target, amount = transfer.values()
            assert balances[source] < 0 < balances[target] and amount > 0
            movement[source] -= amount
            movement[target] += amount
        assert movement == balances
    with pytest.raises(ValueError):
        minimum_transfers({1: -1, 2: 2})


def test_large_ledger_with_distinct_balances():
    random = Random(29)
    balances = {i: random.randint(-1000, 1000) * 5 for i in range(39)}
    balances[39] = -sum(balances.values())
    movements = Counter()
    transfers = minimum_transfers(balances)
    for transfer in transfers:
        movements[transfer["from_player"]] -= transfer["amount_mmk"]
        movements[transfer["to_player"]] += transfer["amount_mmk"]
    assert movements == balances
