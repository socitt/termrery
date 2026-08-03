"""Camera rotation and perspective projection.

World space is heliocentric-ecliptic: +z is ecliptic north, the planets
orbit near the xy-plane. View space is (right, depth, up), with the
camera at the origin looking down +depth -- so `depth` is exactly the
painter's-algorithm sort key, largest first.

Pure functions only; no curses.
"""

from __future__ import annotations

import math

# Terminal cells are roughly twice as tall as they are wide, so one
# world unit must cover twice as many columns as rows or every circular
# orbit renders as an ellipse squashed along the horizontal.
CHAR_ASPECT = 2.0

# Distance from eye to projection plane, in display units. Larger is a
# flatter, more orthographic system; smaller exaggerates the depth cue.
# 30 against a ~5.5-unit system is a visible but gentle cue -- small
# enough values make the near side of the outer orbits balloon off the
# screen (see `perspective_headroom`, which pays for exactly that).
DEFAULT_FOCAL_LENGTH = 30.0

# A point at depth <= -focal_length is at or behind the eye, where the
# projection diverges. Clipped with a small margin rather than at exact
# equality so nothing lands thousands of columns off-screen.
NEAR_PLANE_EPSILON = 0.25


def camera_trig(azimuth: float, elevation: float) -> tuple[float, float, float, float]:
    """Precompute the four trig terms `rotate_point` needs.

    Hoisted out of the per-point loop: with orbit rings there are
    hundreds of points per frame but only one camera, and sin/cos are
    not cheap under x86 emulation.
    """
    return (
        math.sin(azimuth),
        math.cos(azimuth),
        math.sin(elevation),
        math.cos(elevation),
    )


def rotate_point(
    x: float, y: float, z: float, trig: tuple[float, float, float, float]
) -> tuple[float, float, float]:
    """Rotate a world point into view space: (right, depth, up).

    Azimuth spins the camera about the ecliptic pole; elevation then
    lifts it above the ecliptic, so elevation = pi/2 looks straight down
    on the plane and elevation = 0 views it edge-on. Zero for both is
    the identity: (x, y, z) maps to (x, y, z).
    """
    sin_az, cos_az, sin_el, cos_el = trig
    right = x * cos_az - y * sin_az
    planar = x * sin_az + y * cos_az
    return (right, planar * cos_el - z * sin_el, planar * sin_el + z * cos_el)


def project(
    right: float,
    depth: float,
    up: float,
    width: int,
    height: int,
    scale: float,
    focal_length: float = DEFAULT_FOCAL_LENGTH,
    aspect: float = CHAR_ASPECT,
) -> tuple[float, float, float] | None:
    """Project a view-space point to (column, row, foreshortening).

    Returns None for points at or behind the eye. Column and row are
    floats in screen coordinates -- row grows downward, so `up` is
    subtracted -- and the caller rounds and clips them.
    """
    denominator = focal_length + depth
    if denominator <= NEAR_PLANE_EPSILON:
        return None
    foreshortening = focal_length / denominator
    column = (width - 1) * 0.5 + right * scale * foreshortening * aspect
    row = (height - 1) * 0.5 - up * scale * foreshortening
    return (column, row, foreshortening)


def fit_scale(
    max_radius: float,
    width: int,
    height: int,
    margin: int = 2,
    aspect: float = CHAR_ASPECT,
) -> float:
    """Display units -> character rows, chosen so the outermost orbit fits.

    Whichever screen axis is tighter wins. The horizontal budget is
    divided by `aspect` because each world unit already spends `aspect`
    columns there.
    """
    half_rows = max((height - 1) * 0.5 - margin, 1.0)
    half_columns = max(((width - 1) * 0.5 - margin) / aspect, 1.0)
    if max_radius <= 0.0:
        return 1.0
    return min(half_rows, half_columns) / max_radius


def perspective_headroom(
    max_radius: float, focal_length: float = DEFAULT_FOCAL_LENGTH
) -> float:
    """Largest foreshortening any point within `max_radius` can receive.

    `fit_scale` sizes the system as if it were flat; perspective then
    magnifies whatever swings toward the viewer, which would push the
    near edge of the outermost orbit off the screen. Dividing the fitted
    scale by this keeps the whole sphere of radius `max_radius` inside
    the frame at every camera angle, at the cost of a slightly smaller
    picture.
    """
    nearest = focal_length - max_radius
    if nearest <= NEAR_PLANE_EPSILON:
        return focal_length / NEAR_PLANE_EPSILON
    return max(focal_length / nearest, 1.0)
