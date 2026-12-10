"""Geospatial helpers must be accurate and never throw on dirty input."""

from __future__ import annotations

import math

import pytest

from app.core import geo


def test_haversine_one_degree_latitude() -> None:
    distance = geo.haversine_m(9.0, 76.0, 10.0, 76.0)
    assert 111_000 < distance < 112_000


def test_haversine_rejects_nan() -> None:
    with pytest.raises(geo.GeoInputError):
        geo.haversine_m(float("nan"), 76.0, 10.0, 76.0)


@pytest.mark.parametrize(
    "lat,lon,valid",
    [
        (9.97, 76.29, True),
        (-90, 180, True),
        (91, 76.29, False),
        (9.97, 181, False),
        (float("inf"), 76.29, False),
        ("north", 76.29, False),
        (None, None, False),
    ],
)
def test_is_valid_coordinate(lat, lon, valid) -> None:
    assert geo.is_valid_coordinate(lat, lon) is valid


def test_bbox_from_center_contains_centre() -> None:
    min_lat, min_lon, max_lat, max_lon = geo.bbox_from_center(9.97, 76.29, 2500)
    assert min_lat < 9.97 < max_lat
    assert min_lon < 76.29 < max_lon
    assert max_lon - min_lon > max_lat - min_lat  # longitude degrees are shorter


def test_bbox_rejects_negative_radius() -> None:
    with pytest.raises(geo.GeoInputError):
        geo.bbox_from_center(9.97, 76.29, -5)


def test_sanitize_line_drops_bad_vertices_and_duplicates() -> None:
    raw = [[76.29, 9.97], [None, 9.97], [76.30, 9.98], [76.30, 9.98], ["x", "y"], [76.31, 9.99]]
    assert geo.sanitize_line(raw) == [[76.29, 9.97], [76.3, 9.98], [76.31, 9.99]]
    # Latitude must stay inside the WGS84 range even when given in lon/lat order.
    assert geo.sanitize_line([[9.97, 176.0]]) == []


def test_sanitize_line_handles_none() -> None:
    assert geo.sanitize_line(None) == []


def test_offset_point_moves_north() -> None:
    lat, lon = geo.offset_point(9.97, 76.29, 0.0, 1000.0)
    assert lat > 9.97
    assert math.isclose(lon, 76.29, abs_tol=1e-6)


def test_offset_point_rejects_bad_origin() -> None:
    with pytest.raises(geo.GeoInputError):
        geo.offset_point(float("nan"), 76.29, 0.0, 100.0)


def test_geojson_builders() -> None:
    point = geo.point_feature(9.97, 76.29, {"kind": "node"})
    assert point["geometry"]["coordinates"] == [76.29, 9.97]
    line = geo.line_feature([[76.29, 9.97], [76.30, 9.98]], {"kind": "route"})
    assert line["geometry"]["type"] == "LineString"
    collection = geo.feature_collection([point, line, "junk"], {"origin": "Edappally"})
    assert collection["type"] == "FeatureCollection"
    assert len(collection["features"]) == 2
    assert collection["properties"]["origin"] == "Edappally"


def test_clamp_and_finite() -> None:
    assert geo.clamp(5, 0, 1) == 1
    assert geo.is_finite_number("12.5")
    assert not geo.is_finite_number("twelve")
