"""Balancing authorities supported in v1 and the weather points used for each.

Weather points are hand-picked: one or two load centres plus the main wind or solar
build-out area of each grid, so the model sees both demand drivers (temperature)
and supply drivers (wind, irradiance). Coordinates are approximate city/region centroids.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class WeatherPoint:
    name: str
    lat: float
    lon: float


@dataclass(frozen=True)
class Region:
    code: str
    name: str
    tz: str
    points: tuple[WeatherPoint, ...]


REGIONS: dict[str, Region] = {
    r.code: r
    for r in [
        Region(
            "CISO",
            "California ISO",
            "America/Los_Angeles",
            (
                WeatherPoint("los_angeles", 34.05, -118.24),
                WeatherPoint("bay_area", 37.77, -122.42),
                WeatherPoint("mojave_solar", 35.05, -117.80),
            ),
        ),
        Region(
            "ERCO",
            "ERCOT (Texas)",
            "America/Chicago",
            (
                WeatherPoint("houston", 29.76, -95.37),
                WeatherPoint("dallas", 32.78, -96.80),
                WeatherPoint("west_tx_wind", 32.25, -101.48),
            ),
        ),
        Region(
            "PJM",
            "PJM Interconnection",
            "America/New_York",
            (
                WeatherPoint("philadelphia", 39.95, -75.17),
                WeatherPoint("chicago", 41.88, -87.63),
                WeatherPoint("columbus", 39.96, -83.00),
            ),
        ),
        Region(
            "MISO",
            "Midcontinent ISO",
            "America/Chicago",
            (
                WeatherPoint("minneapolis", 44.98, -93.27),
                WeatherPoint("iowa_wind", 42.50, -94.20),
                WeatherPoint("detroit", 42.33, -83.05),
            ),
        ),
        Region(
            "NYIS",
            "New York ISO",
            "America/New_York",
            (
                WeatherPoint("nyc", 40.71, -74.01),
                WeatherPoint("albany", 42.65, -73.75),
                WeatherPoint("buffalo", 42.89, -78.88),
            ),
        ),
    ]
}


class UnknownRegionError(KeyError):
    pass


def get_region(code: str) -> Region:
    try:
        return REGIONS[code.upper()]
    except KeyError as exc:
        raise UnknownRegionError(code) from exc
