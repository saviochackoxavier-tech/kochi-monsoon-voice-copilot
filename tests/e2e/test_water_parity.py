"""Browser parity: the offline engine must match the server for the whole network.

Every distinct Water Metro terminal node is charted, so the matrix is compared
over all ordered terminal pairs and over several synthetic surge scenarios whose
hydro-clearance prunes produce different blocked-node sets.  Each case runs the
real cached snapshot in an offline browser tab and the real ``/risk/matrix``
endpoint under the same scenario.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.e2e

VIEWPORT = {"width": 1440, "height": 900}

# Scenarios are applied before the tab caches its snapshot, so the offline
# snapshot and the server matrix read identical tide/rainfall/backflow inputs.
CALM = {"water_level_m": 1.18, "rainfall_24h_mm": 42.0, "canal_backflow_mm": 0.0}
LIGHT_SURGE = {"water_level_m": 1.5, "rainfall_24h_mm": 60.0, "canal_backflow_mm": 300.0}
MID_SURGE = {"water_level_m": 1.7, "rainfall_24h_mm": 90.0, "canal_backflow_mm": 340.0}
HEAVY_SURGE = {"water_level_m": 2.0, "rainfall_24h_mm": 120.0, "canal_backflow_mm": 380.0}

CASES = [
    pytest.param(CALM, "suv", frozenset(), id="calm-suv-clear-chart"),
    pytest.param(
        LIGHT_SURGE,
        "scooter",
        frozenset({"Kaloor", "Kundannoor", "MG Road", "South Railway Station", "Thevara"}),
        id="light-surge-scooter-five-pruned",
    ),
    pytest.param(
        LIGHT_SURGE,
        "hatchback",
        frozenset({"Kundannoor", "MG Road", "South Railway Station"}),
        id="light-surge-hatchback-three-pruned",
    ),
    pytest.param(
        MID_SURGE,
        "suv",
        frozenset({"MG Road", "South Railway Station"}),
        id="mid-surge-suv-risk-pruned",
    ),
    pytest.param(
        HEAVY_SURGE,
        "sedan",
        frozenset(
            {
                "Fort Kochi",
                "Kaloor",
                "Kundannoor",
                "MG Road",
                "South Railway Station",
                "Thevara",
            }
        ),
        id="heavy-surge-sedan-six-pruned",
    ),
]

# Route-relevant summary fields.  Sluice countdowns are wall-clock dependent and
# are deliberately excluded; everything that decides a route is compared.
PARITY_SUMMARY_FIELDS = (
    "mode",
    "route_minutes",
    "water_minutes",
    "wait_minutes",
    "direct_minutes",
    "detour_minutes",
    "detour_active",
    "reachable",
    "path",
    "advisory",
    "avoided",
    "penalty_fallback",
    "path_max_depth_mm",
    "clearance_margin_mm",
    "wading_mm",
    "level",
    "max_risk",
    "origin_risk",
    "destination_risk",
    "hazard_nodes",
    "waterlogging_penalties",
)

TERMINAL_NODES_JS = """
() => {
  const terminals = (window.__kochi.snapshot.water.terminals || []).map(
    (terminal) => terminal.node
  );
  return Array.from(new Set(terminals)).sort();
}
"""

# Runs the shipped offline engine in the tab against the cached snapshot.
ENGINE_BATCH_JS = """
(args) => {
  const snapshot = window.__kochi.snapshot || window.KochiOffline.state.snapshot;
  return args.pairs.map((pair) => {
    const matrix = window.KochiEngine.buildMatrix(snapshot, pair[0], pair[1], {
      vehicle: args.vehicle,
      amphibious: true,
    });
    const properties = matrix.properties;
    const blocked = matrix.features
      .filter((feature) => feature.properties.kind === "node")
      .filter(
        (feature) => feature.properties.impassable || !feature.properties.passable
      )
      .map((feature) => feature.properties.node);
    return {
      summary: properties.summary,
      used: properties.amphibious.used,
      legs: properties.amphibious.legs,
      transfers: properties.amphibious.transfers,
      hydro: {
        path_max_depth_mm: properties.hydro.path_max_depth_mm,
        clearance_margin_mm: properties.hydro.clearance_margin_mm,
        pruned_edges: properties.hydro.pruned_edges,
        safe: properties.hydro.safe,
        reachable: properties.hydro.reachable,
      },
      blocked: blocked,
    };
  });
}
"""


def _summary_slice(summary: dict) -> dict:
    return {key: summary[key] for key in PARITY_SUMMARY_FIELDS}


def _blocked_nodes(matrix: dict) -> set:
    """Nodes the server refuses: surge-impassable or deeper than the wading limit."""
    return {
        feature["properties"]["node"]
        for feature in matrix["features"]
        if feature["properties"]["kind"] == "node"
        and (
            feature["properties"]["impassable"]
            or not feature["properties"]["passable"]
        )
    }


def _assert_stitch_arithmetic(result: dict, label: str) -> None:
    summary = result["summary"]
    legs = result["legs"]
    water_legs = [leg for leg in legs if leg["type"] == "water"]
    assert len(water_legs) == 1, label
    road_minutes = sum(leg["minutes"] for leg in legs if leg["type"] == "road")
    water_leg = water_legs[0]
    total = road_minutes + water_leg["minutes"] + water_leg["wait_min"]
    assert summary["route_minutes"] == round(total, 1), (
        f"{label}: {summary['route_minutes']} != road {road_minutes} + "
        f"crossing {water_leg['minutes']} + wait {water_leg['wait_min']}"
    )
    assert summary["water_minutes"] == water_leg["minutes"], label
    assert summary["wait_minutes"] == water_leg["wait_min"], label


@pytest.mark.parametrize("scenario,vehicle,expected_blocked", CASES)
def test_offline_engine_matches_server_for_every_terminal_pair(
    api, browser, server, scenario: dict, vehicle: str, expected_blocked: frozenset
) -> None:
    assert api.post("/api/v1/sim/scenario", json=scenario).status_code == 200

    context = browser.new_context(viewport=VIEWPORT)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(f"pageerror: {error}"))
    page.on(
        "console",
        lambda message: errors.append(f"console.error: {message.text}")
        if message.type == "error"
        else None,
    )
    try:
        page.goto(server + "/")
        page.wait_for_function(
            "() => navigator.serviceWorker && navigator.serviceWorker.controller",
            timeout=20000,
        )
        page.reload()
        page.wait_for_function(
            "() => window.__kochi && window.__kochi.snapshot && window.__kochi.snapshot.graph",
            timeout=20000,
        )

        # The cached snapshot must be the one built under this scenario, or the
        # comparison would silently run against stale readings.
        cached = page.evaluate(
            """() => ({
              tide: window.__kochi.snapshot.tide.water_level_m,
              rainfall: window.__kochi.snapshot.rainfall.rainfall_24h_mm,
              backflow: window.__kochi.snapshot.hydro.backflow_mm,
            })"""
        )
        assert cached == {
            "tide": scenario["water_level_m"],
            "rainfall": scenario["rainfall_24h_mm"],
            "backflow": scenario["canal_backflow_mm"],
        }, f"snapshot is not from the active scenario: {cached}"

        terminals = page.evaluate(TERMINAL_NODES_JS)
        assert len(terminals) == 5, terminals
        pairs = [[a, b] for a in terminals for b in terminals if a != b]

        context.set_offline(True)
        page.reload()
        page.wait_for_function(
            "() => document.querySelector('#route-status').textContent.includes('ROUTE COMPUTED')",
            timeout=15000,
        )
        assert page.get_attribute("#network-mode", "data-mode") == "offline"
        computed = page.evaluate(
            ENGINE_BATCH_JS, {"pairs": pairs, "vehicle": vehicle}
        )
        assert len(computed) == len(pairs)

        water_routes = 0
        road_routes = 0
        blocked = set()
        for result, (origin, destination) in zip(computed, pairs):
            label = f"{vehicle} {origin}->{destination}"
            server_matrix = api.get(
                "/api/v1/risk/matrix",
                params={
                    "origin": origin,
                    "destination": destination,
                    "vehicle": vehicle,
                    "amphibious": "true",
                },
            ).json()
            server_props = server_matrix["properties"]
            server_blocked = _blocked_nodes(server_matrix)
            blocked.update(server_blocked)
            assert set(result["blocked"]) == server_blocked, label

            assert _summary_slice(result["summary"]) == _summary_slice(
                server_props["summary"]
            ), label
            assert result["used"] is server_props["amphibious"]["used"], label
            assert result["legs"] == server_props["amphibious"]["legs"], label
            assert result["hydro"] == {
                key: server_props["hydro"][key] for key in result["hydro"]
            }, label
            assert [
                (transfer["terminal"], transfer["node"])
                for transfer in result["transfers"]
            ] == [
                (transfer["terminal"], transfer["node"])
                for transfer in server_props["amphibious"]["transfers"]
            ], label

            # A blocked node is a hard constraint for the offline engine too.
            # The requested endpoints are exempt: both routers always let a
            # commuter leave the origin and arrive at the destination.
            hard_blocked = expected_blocked - {origin, destination}
            for leg in result["legs"]:
                if leg["type"] == "road":
                    assert set(leg["path"]).isdisjoint(hard_blocked), (
                        f"{label}: road leg {leg['path']} crossed "
                        f"{sorted(set(leg['path']) & hard_blocked)}"
                    )
            assert set(result["summary"]["path"]).isdisjoint(hard_blocked), label

            if result["used"]:
                water_routes += 1
                _assert_stitch_arithmetic(result, label)
            elif result["summary"]["reachable"]:
                road_routes += 1

        assert blocked == set(expected_blocked), (
            f"{vehicle}: server blocked {sorted(blocked)}, "
            f"expected {sorted(expected_blocked)}"
        )
        # Every case must exercise both plan shapes, or it proves nothing.
        assert water_routes > 0, f"{vehicle}: no stitched route in this case"
        assert road_routes > 0, f"{vehicle}: no all-road route in this case"
        assert errors == [], "\n".join(errors)
    finally:
        context.close()


def test_cases_cover_distinct_blocked_node_sets() -> None:
    sets = [case.values[2] for case in CASES]
    assert frozenset() in sets
    assert len(set(sets)) == len(sets), "scenario cases must pin distinct prunes"
