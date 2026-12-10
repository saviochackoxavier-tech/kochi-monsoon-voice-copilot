"""Property-style invariants for the Water Metro stitching router.

The router is deterministic, so the properties are exercised over every ordered
terminal pair and a matrix of blocked-node sets rather than over random input.
"""

from __future__ import annotations

from itertools import permutations
from typing import FrozenSet

import pytest

from app.core import water

TERMINAL_PAIRS = list(permutations(water.TERMINALS, 2))
PAIR_CASES = [
    pytest.param(origin, destination, id=f"{origin}->{destination}")
    for origin, destination in TERMINAL_PAIRS
]

BLOCKED_COMBINATIONS = [
    frozenset({"MG Road"}),
    frozenset({"MG Road", "South Railway Station"}),
    frozenset({"Kaloor", "Marine Drive"}),
    frozenset({"Thevara", "Fort Kochi"}),
    frozenset({"Vyttila", "Kakkanad"}),
    frozenset({"MG Road", "South Railway Station", "Marine Drive"}),
    frozenset({"Kundannoor", "Kaloor"}),
]
BLOCKED_CASES = [
    pytest.param(blocked, id="+".join(sorted(blocked))) for blocked in BLOCKED_COMBINATIONS
]


def _assert_stitched_invariants(
    result: dict,
    start: str,
    end: str,
    blocked: FrozenSet[str],
) -> None:
    assert result is not None
    assert result["mode"] == "amphibious"

    legs = result["legs"]
    assert [leg["type"] for leg in legs] == ["road", "water", "road"]

    road_legs = [leg for leg in legs if leg["type"] == "road"]
    water_legs = [leg for leg in legs if leg["type"] == "water"]
    assert len(road_legs) == 2
    assert len(water_legs) == 1
    water_leg = water_legs[0]

    # The public minutes must be exactly the sum of the two road legs, the
    # crossing and the boarding/transfer wait.
    road_minutes = sum(leg["minutes"] for leg in road_legs)
    leg_minutes = road_minutes + water_leg["minutes"] + water_leg["wait_min"]
    assert result["minutes"] == round(leg_minutes, 1), (
        f"stitched {result['minutes']} != road {road_minutes} + "
        f"crossing {water_leg['minutes']} + wait {water_leg['wait_min']}"
    )
    assert result["water_minutes"] == water_leg["minutes"]
    assert result["wait_minutes"] == water_leg["wait_min"]
    assert water_leg["wait_min"] == water.BOARDING_WAIT_MIN + water.TRANSFER_MIN

    # The stitched path must begin and end at the requested chart nodes, and
    # the two road legs must connect the requested endpoints to the terminals.
    assert result["path"][0] == start
    assert result["path"][-1] == end
    assert road_legs[0]["from"] == start
    assert road_legs[0]["path"][-1] == road_legs[0]["to"]
    assert road_legs[0]["to"] == water.TERMINALS[water_leg["from"]].node
    assert road_legs[-1]["from"] == water.TERMINALS[water_leg["to"]].node
    assert road_legs[-1]["path"][0] == road_legs[-1]["from"]
    assert road_legs[-1]["to"] == end
    assert len(result["transfers"]) == 2
    assert [transfer["terminal"] for transfer in result["transfers"]] == [
        water_leg["from"],
        water_leg["to"],
    ]

    # A blocked node is a hard road-leg constraint, not a soft preference.
    road_nodes = {name for leg in road_legs for name in leg["path"]}
    assert road_nodes.isdisjoint(blocked), (
        f"road leg crossed blocked nodes: {sorted(road_nodes & blocked)}"
    )
    assert set(result["path"]).isdisjoint(blocked), (
        f"stitched path crossed blocked nodes: {sorted(set(result['path']) & blocked)}"
    )
    assert all(transfer["node"] not in blocked for transfer in result["transfers"])


@pytest.mark.parametrize("origin,destination", PAIR_CASES)
def test_every_terminal_pair_has_consistent_stitched_minutes(
    origin: str, destination: str
) -> None:
    start = water.TERMINALS[origin].node
    end = water.TERMINALS[destination].node
    result = water.plan(start, end, frozenset())
    _assert_stitched_invariants(result, start, end, frozenset())


@pytest.mark.parametrize("blocked", BLOCKED_CASES)
def test_blocked_node_combinations_never_appear_on_a_road_leg(
    blocked: FrozenSet[str],
) -> None:
    planned = 0
    for origin, destination in TERMINAL_PAIRS:
        start = water.TERMINALS[origin].node
        end = water.TERMINALS[destination].node
        if start in blocked or end in blocked:
            continue  # a blocked origin/destination is not a "crossing"
        result = water.plan(start, end, blocked)
        if result is None:
            continue
        planned += 1
        _assert_stitched_invariants(result, start, end, blocked)

    # Guard against a vacuous pass: each combination still has viable pairs.
    assert planned > 0, f"no terminal pair was routable with {sorted(blocked)} blocked"
