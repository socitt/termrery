"""Orbital elements for the Sun's eight planets.

Elements are J2000 mean values (semi-major axis in AU, sidereal period
in days, inclination to the ecliptic in degrees, mean longitude at the
J2000.0 epoch in degrees), from the JPL/NASA planetary fact sheets.

`color` is a plain name rather than a curses constant so this module
stays importable without a terminal -- //cli maps the names onto
curses colors at startup.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Body:
    """One planet's orbit and how to draw it."""

    name: str
    semi_major_axis_au: float
    period_days: float
    inclination_deg: float
    epoch_longitude_deg: float
    glyph: str
    ascii_glyph: str
    color: str


# Drawn at the origin every frame, so it needs no orbital elements.
SUN_GLYPH = "☀"  # ☀
SUN_ASCII_GLYPH = "*"
SUN_COLOR = "yellow"

PLANETS = (
    # Mercury's glyph must not be the middle dot the orbit trails use, or
    # the planet vanishes into its own ring; same for its ASCII fallback.
    Body("Mercury", 0.38710, 87.969, 7.005, 252.251, "•", "o", "white"),
    Body("Venus", 0.72333, 224.701, 3.395, 181.980, "○", "o", "yellow"),
    Body("Earth", 1.00000, 365.256, 0.000, 100.464, "●", "O", "cyan"),
    Body("Mars", 1.52371, 686.980, 1.850, 355.453, "●", "O", "red"),
    Body("Jupiter", 5.20289, 4332.589, 1.303, 34.404, "●", "@", "yellow"),
    Body("Saturn", 9.53667, 10759.22, 2.485, 49.944, "●", "@", "white"),
    Body("Uranus", 19.18916, 30685.4, 0.773, 313.232, "●", "O", "cyan"),
    Body("Neptune", 30.06992, 60189.0, 1.770, 304.880, "●", "O", "blue"),
)

# Longest period in the system; the HUD reports simulated time against
# it, and it is the natural upper bound for a "one full lap" test.
MAX_PERIOD_DAYS = max(body.period_days for body in PLANETS)
