"""Heliocentric 3-D positions from Keplerian elements.

Orbits are treated as circles in a plane tilted by the body's
inclination: eccentricity is ignored. For the eight planets the largest
eccentricity is Mercury's 0.206, so the shape error is a few percent of
the orbit radius -- invisible at one-character resolution, and it buys
a closed-form position with no Kepler-equation iteration to run every
frame on an emulated CPU.

Pure functions only; no curses, no global state.
"""

from __future__ import annotations

import math

TAU = math.tau

# ---------------------------------------------------------------------
# Tunable constants (see also cli/render.py for the render-loop knobs).
# ---------------------------------------------------------------------

# Neptune orbits 78x farther out than Mercury. Drawn to scale, either
# the inner system collapses into the Sun or the outer planets fall off
# the screen, so display radius is r ** DISTANCE_EXPONENT: monotonic,
# direction-preserving, and it pulls that 78x spread down to about 8x.
# 1.0 gives a true-scale (and, on a phone screen, useless) plot.
DISTANCE_EXPONENT = 0.5

# Points per orbit ring. Every sample is rotated and projected on every
# frame, so this is the single biggest lever on frame cost: 8 planets x
# 32 points = 256 transforms/frame.
#
# Measured on iSH at 80x24, complete frames (transform + curses draw +
# refresh) against the 40ms budget FRAME_INTERVAL_MS allows:
#
#     16 samples   12.0 ms      32 samples   15.8 ms
#     24 samples   15.4 ms      48 samples   21.3 ms
#
# 32 keeps the rings visually continuous on the inner orbits while
# leaving well over half the frame budget spare on a slower device.
# Drop to 16 if it still feels sluggish; --orbit-samples sets it per run.
ORBIT_SAMPLES = 32


def orbital_angle(period_days: float, epoch_longitude_deg: float, t_days: float) -> float:
    """Heliocentric longitude in radians at `t_days` after J2000, in [0, TAU).

    At t=0 this is just the body's mean longitude at epoch.
    """
    if period_days <= 0.0:
        raise ValueError(f"period must be positive, got {period_days}")
    angle = math.radians(epoch_longitude_deg) + TAU * (t_days / period_days)
    return angle % TAU


def position_at(
    semi_major_axis_au: float,
    period_days: float,
    inclination_deg: float,
    epoch_longitude_deg: float,
    t_days: float,
) -> tuple[float, float, float]:
    """True 3-D heliocentric position in AU: (x, y, z), z = ecliptic north.

    The orbit is a circle of radius `semi_major_axis_au` in the ecliptic
    plane, rotated about the x-axis by the inclination -- so the line of
    nodes lies along +x and a zero-inclination body stays at z = 0.
    """
    theta = orbital_angle(period_days, epoch_longitude_deg, t_days)
    inclination = math.radians(inclination_deg)
    x = semi_major_axis_au * math.cos(theta)
    in_plane_y = semi_major_axis_au * math.sin(theta)
    return (
        x,
        in_plane_y * math.cos(inclination),
        in_plane_y * math.sin(inclination),
    )


def compress(
    point: tuple[float, float, float], exponent: float = DISTANCE_EXPONENT
) -> tuple[float, float, float]:
    """Shrink a position radially to display units, keeping its direction.

    |compress(p)| == |p| ** exponent, so ordering by distance from the
    Sun is preserved and no planet can be pulled inside another's orbit.
    """
    x, y, z = point
    radius = math.sqrt(x * x + y * y + z * z)
    if radius == 0.0:
        return (0.0, 0.0, 0.0)
    scale = radius**exponent / radius
    return (x * scale, y * scale, z * scale)


def display_position(
    semi_major_axis_au: float,
    period_days: float,
    inclination_deg: float,
    epoch_longitude_deg: float,
    t_days: float,
    exponent: float = DISTANCE_EXPONENT,
) -> tuple[float, float, float]:
    """`position_at` in display units -- what the renderer actually plots."""
    return compress(
        position_at(
            semi_major_axis_au,
            period_days,
            inclination_deg,
            epoch_longitude_deg,
            t_days,
        ),
        exponent,
    )


def orbit_ring(
    semi_major_axis_au: float,
    inclination_deg: float,
    samples: int = ORBIT_SAMPLES,
    exponent: float = DISTANCE_EXPONENT,
) -> tuple[tuple[float, float, float], ...]:
    """One full orbit sampled evenly, in display units.

    Time-independent, so the renderer builds these once at startup and
    only re-rotates them per frame.
    """
    if samples < 3:
        raise ValueError(f"need at least 3 samples, got {samples}")
    inclination = math.radians(inclination_deg)
    cos_i = math.cos(inclination)
    sin_i = math.sin(inclination)
    ring = []
    for index in range(samples):
        theta = TAU * index / samples
        x = semi_major_axis_au * math.cos(theta)
        in_plane_y = semi_major_axis_au * math.sin(theta)
        ring.append(compress((x, in_plane_y * cos_i, in_plane_y * sin_i), exponent))
    return tuple(ring)


def system_radius(
    semi_major_axis_au: float, exponent: float = DISTANCE_EXPONENT
) -> float:
    """Display-unit radius of an orbit -- used to fit the system on screen."""
    return semi_major_axis_au**exponent
