"""Unit tests for camera rotation and perspective projection."""

from __future__ import annotations

import math
import unittest

from orrery.camera import (
    CHAR_ASPECT,
    DEFAULT_FOCAL_LENGTH,
    camera_trig,
    fit_scale,
    perspective_headroom,
    project,
    rotate_point,
)
from orrery.orbits import orbit_ring

WIDTH = 80
HEIGHT = 24
SCALE = 2.0


def length(point: tuple[float, float, float]) -> float:
    x, y, z = point
    return math.sqrt(x * x + y * y + z * z)


class RotationTest(unittest.TestCase):
    def test_zero_rotation_is_the_identity(self):
        trig = camera_trig(0.0, 0.0)
        for point in ((0.0, 0.0, 0.0), (1.0, 2.0, 3.0), (-4.5, 0.25, -1.0)):
            with self.subTest(point=point):
                rotated = rotate_point(*point, trig)
                for axis in range(3):
                    self.assertAlmostEqual(rotated[axis], point[axis], places=12)

    def test_rotation_preserves_length(self):
        """Rotation is rigid: no point may drift toward or away from the Sun."""
        trig = camera_trig(0.7, -1.1)
        for point in ((1.0, 0.0, 0.0), (0.0, 3.0, 4.0), (-2.0, 1.5, 0.75)):
            with self.subTest(point=point):
                self.assertAlmostEqual(
                    length(rotate_point(*point, trig)), length(point), places=12
                )

    def test_quarter_azimuth_swings_x_into_depth(self):
        rotated = rotate_point(1.0, 0.0, 0.0, camera_trig(math.pi / 2, 0.0))
        self.assertAlmostEqual(rotated[0], 0.0, places=12)
        self.assertAlmostEqual(rotated[1], 1.0, places=12)
        self.assertAlmostEqual(rotated[2], 0.0, places=12)

    def test_full_elevation_looks_straight_down_on_the_ecliptic(self):
        """At elevation pi/2 the ecliptic maps flat onto the screen plane."""
        trig = camera_trig(0.0, math.pi / 2)
        right, depth, up = rotate_point(3.0, 5.0, 0.0, trig)
        self.assertAlmostEqual(right, 3.0, places=12)
        self.assertAlmostEqual(up, 5.0, places=12)
        self.assertAlmostEqual(depth, 0.0, places=12)

    def test_positive_elevation_pushes_ecliptic_north_toward_the_viewer(self):
        """Looking down from above, +z is nearer than the plane (less depth)."""
        trig = camera_trig(0.0, 0.6)
        _, plane_depth, _ = rotate_point(0.0, 1.0, 0.0, trig)
        _, north_depth, _ = rotate_point(0.0, 1.0, 1.0, trig)
        self.assertLess(north_depth, plane_depth)


class ProjectionTest(unittest.TestCase):
    def test_origin_at_zero_rotation_lands_at_screen_center(self):
        right, depth, up = rotate_point(0.0, 0.0, 0.0, camera_trig(0.0, 0.0))
        projected = project(right, depth, up, WIDTH, HEIGHT, SCALE)
        self.assertIsNotNone(projected)
        column, row, foreshortening = projected
        self.assertAlmostEqual(column, (WIDTH - 1) * 0.5, places=12)
        self.assertAlmostEqual(row, (HEIGHT - 1) * 0.5, places=12)
        self.assertAlmostEqual(foreshortening, 1.0, places=12)

    def test_up_moves_toward_the_top_of_the_screen(self):
        below = project(0.0, 0.0, -1.0, WIDTH, HEIGHT, SCALE)
        above = project(0.0, 0.0, 1.0, WIDTH, HEIGHT, SCALE)
        self.assertLess(above[1], below[1])

    def test_aspect_correction_stretches_the_horizontal_axis(self):
        center_column = (WIDTH - 1) * 0.5
        center_row = (HEIGHT - 1) * 0.5
        sideways = project(1.0, 0.0, 0.0, WIDTH, HEIGHT, SCALE)[0] - center_column
        upward = center_row - project(0.0, 0.0, 1.0, WIDTH, HEIGHT, SCALE)[1]
        self.assertAlmostEqual(sideways / upward, CHAR_ASPECT, places=12)

    def test_nearer_points_appear_larger(self):
        near = project(1.0, -4.0, 0.0, WIDTH, HEIGHT, SCALE)
        far = project(1.0, 4.0, 0.0, WIDTH, HEIGHT, SCALE)
        center = (WIDTH - 1) * 0.5
        self.assertGreater(near[2], far[2])
        self.assertGreater(abs(near[0] - center), abs(far[0] - center))

    def test_points_at_or_behind_the_eye_are_clipped(self):
        for depth in (-DEFAULT_FOCAL_LENGTH, -DEFAULT_FOCAL_LENGTH - 5.0, -1e9):
            with self.subTest(depth=depth):
                self.assertIsNone(project(1.0, depth, 0.0, WIDTH, HEIGHT, SCALE))

    def test_a_top_down_orbit_projects_as_a_circle(self):
        """Aspect correction earns its keep: undo it and the ring is round."""
        trig = camera_trig(0.0, math.pi / 2)
        center_column = (WIDTH - 1) * 0.5
        center_row = (HEIGHT - 1) * 0.5
        radii = []
        for point in orbit_ring(1.0, 0.0, samples=32):
            column, row, _ = project(
                *rotate_point(*point, trig), WIDTH, HEIGHT, SCALE
            )
            column_offset = (column - center_column) / CHAR_ASPECT
            row_offset = row - center_row
            radii.append(math.hypot(column_offset, row_offset))
        self.assertAlmostEqual(min(radii), max(radii), places=9)


class DepthSortTest(unittest.TestCase):
    def test_sorting_by_depth_draws_far_before_near(self):
        """Painter's algorithm: the nearest body must be painted last."""
        trig = camera_trig(0.0, 0.0)
        world = {"far": (0.0, 5.0, 0.0), "middle": (0.0, 0.0, 0.0), "near": (0.0, -5.0, 0.0)}
        items = [
            (rotate_point(*position, trig)[1], name)
            for name, position in world.items()
        ]
        items.sort(reverse=True)
        self.assertEqual([name for _, name in items], ["far", "middle", "near"])


class FitScaleTest(unittest.TestCase):
    def test_outermost_orbit_stays_on_screen(self):
        max_radius = 5.5
        scale = fit_scale(max_radius, WIDTH, HEIGHT)
        trig = camera_trig(0.0, math.pi / 2)
        for point in orbit_ring(max_radius**2, 0.0, samples=64):
            column, row, _ = project(
                *rotate_point(*point, trig), WIDTH, HEIGHT, scale
            )
            self.assertGreaterEqual(round(column), 0)
            self.assertLess(round(column), WIDTH)
            self.assertGreaterEqual(round(row), 0)
            self.assertLess(round(row), HEIGHT)

    def test_tighter_axis_wins(self):
        """A wide, short terminal is limited by its rows."""
        self.assertAlmostEqual(
            fit_scale(1.0, 400, 24), ((24 - 1) * 0.5 - 2), places=12
        )

    def test_degenerate_inputs_do_not_explode(self):
        self.assertGreater(fit_scale(0.0, WIDTH, HEIGHT), 0.0)
        self.assertGreater(fit_scale(1.0, 1, 1), 0.0)


class PerspectiveHeadroomTest(unittest.TestCase):
    def test_headroom_is_never_shrinking(self):
        """It divides the scale, so below 1.0 it would magnify instead."""
        for radius in (0.0, 1.0, 5.5, 29.0, 30.0, 1e6):
            with self.subTest(radius=radius):
                self.assertGreaterEqual(perspective_headroom(radius), 1.0)

    def test_a_bigger_system_needs_more_headroom(self):
        self.assertGreater(perspective_headroom(10.0), perspective_headroom(2.0))

    def test_headroom_keeps_the_near_edge_on_screen(self):
        """The point of the whole function: fit the sphere, not just the disc.

        The nearest point of a system of radius `max_radius` is magnified
        by focal/(focal - max_radius); dividing the fitted scale by that
        must bring it back inside the frame at any camera angle.
        """
        max_radius = 5.5
        scale = fit_scale(max_radius, WIDTH, HEIGHT) / perspective_headroom(max_radius)
        for elevation in (0.0, 0.4, 0.9, math.pi / 2 - 0.01):
            trig = camera_trig(0.3, elevation)
            for point in orbit_ring(max_radius**2, 0.0, samples=64):
                column, row, _ = project(
                    *rotate_point(*point, trig), WIDTH, HEIGHT, scale
                )
                with self.subTest(elevation=elevation):
                    self.assertGreaterEqual(round(column), 0)
                    self.assertLess(round(column), WIDTH)
                    self.assertGreaterEqual(round(row), 0)
                    self.assertLess(round(row), HEIGHT)


if __name__ == "__main__":
    unittest.main()
