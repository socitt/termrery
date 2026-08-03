"""Tests for the render loop's state machine and frame assembly.

These run headlessly: nothing here calls initscr, and `Orrery.collect`
only reaches curses for the A_* attribute constants (plain module-level
ints) and for `color_pair`, which it skips until `init_colors` has run.
"""

from __future__ import annotations

import curses
import math
import unittest
from collections import Counter

from cli.render import (
    DEFAULT_DAYS_PER_SECOND,
    FOOTER_ROWS,
    HEADER_ROWS,
    MAX_ELEVATION,
    MAX_SPEED,
    MIN_SPEED,
    Orrery,
    _cull_overlapping,
    parse_args,
)
from orrery.bodies import PLANETS
from orrery.camera import (
    DEFAULT_FOCAL_LENGTH,
    camera_trig,
    disc_flatten,
    fit_scale,
    project,
    rotate_point,
)

WIDTH = 80
HEIGHT = 24


def make_view(**overrides) -> Orrery:
    view = Orrery(
        days_per_second=overrides.pop("days_per_second", DEFAULT_DAYS_PER_SECOND),
        ascii_only=overrides.pop("ascii_only", True),
        trail_samples=overrides.pop("trail_samples", 16),
    )
    for name, value in overrides.items():
        setattr(view, name, value)
    return view


class KeyHandlingTest(unittest.TestCase):
    def test_q_quits(self):
        for key in (ord("q"), ord("Q")):
            with self.subTest(key=key):
                view = make_view()
                view.handle_key(key)
                self.assertFalse(view.running)

    def test_escape_does_not_quit(self):
        """Regression: ESC starts every arrow sequence, so it must not quit.

        Binding 27 meant a partially-read arrow press killed the app.
        """
        view = make_view()
        view.handle_key(27)
        self.assertTrue(view.running)

    def test_arrow_keys_do_not_quit(self):
        view = make_view()
        for key in (curses.KEY_LEFT, curses.KEY_RIGHT, curses.KEY_UP, curses.KEY_DOWN):
            view.handle_key(key)
        self.assertTrue(view.running)

    def test_space_toggles_pause(self):
        view = make_view()
        self.assertFalse(view.paused)
        view.handle_key(ord(" "))
        self.assertTrue(view.paused)
        view.handle_key(ord(" "))
        self.assertFalse(view.paused)

    def test_speed_keys_move_speed_and_stay_bounded(self):
        view = make_view()
        view.handle_key(ord("+"))
        self.assertGreater(view.speed, 1.0)
        view.handle_key(ord("-"))
        self.assertAlmostEqual(view.speed, 1.0, places=12)
        for _ in range(200):
            view.handle_key(ord("+"))
        self.assertLessEqual(view.speed, MAX_SPEED)
        for _ in range(400):
            view.handle_key(ord("-"))
        self.assertGreaterEqual(view.speed, MIN_SPEED)

    def test_manual_rotation_disables_auto_rotate(self):
        for key in (curses.KEY_LEFT, curses.KEY_RIGHT):
            with self.subTest(key=key):
                view = make_view(auto_rotate=True)
                view.handle_key(key)
                self.assertFalse(view.auto_rotate)

    def test_elevation_is_clamped_to_just_short_of_vertical(self):
        view = make_view()
        for _ in range(500):
            view.handle_key(curses.KEY_UP)
        self.assertLessEqual(view.elevation, MAX_ELEVATION)
        for _ in range(1000):
            view.handle_key(curses.KEY_DOWN)
        self.assertGreaterEqual(view.elevation, -MAX_ELEVATION)

    def test_toggles(self):
        view = make_view()
        for key, attribute in (
            (ord("a"), "auto_rotate"),
            (ord("o"), "show_trails"),
            (ord("l"), "show_labels"),
        ):
            with self.subTest(key=key):
                before = getattr(view, attribute)
                view.handle_key(key)
                self.assertIs(getattr(view, attribute), not before)

    def test_reset_restores_the_default_view(self):
        view = make_view()
        view.handle_key(curses.KEY_LEFT)
        view.handle_key(ord("]"))
        view.handle_key(curses.KEY_UP)
        view.handle_key(ord("r"))
        self.assertTrue(view.auto_rotate)
        self.assertAlmostEqual(view.zoom, 1.0, places=12)

    def test_unbound_keys_are_ignored(self):
        view = make_view()
        for key in (ord("z"), ord("\t"), 999, 0):
            view.handle_key(key)
        self.assertTrue(view.running)


class AdvanceTest(unittest.TestCase):
    def test_time_advances_at_the_configured_rate(self):
        view = make_view(days_per_second=10.0)
        view.advance(2.0)
        self.assertAlmostEqual(view.sim_days, 20.0, places=9)

    def test_speed_multiplies_the_rate(self):
        view = make_view(days_per_second=10.0, speed=4.0)
        view.advance(1.0)
        self.assertAlmostEqual(view.sim_days, 40.0, places=9)

    def test_pause_freezes_time_but_not_the_camera(self):
        view = make_view(paused=True, auto_rotate=True)
        view.advance(1.0)
        self.assertEqual(view.sim_days, 0.0)
        self.assertNotEqual(view.azimuth, 0.0)

    def test_auto_rotate_off_freezes_the_camera(self):
        view = make_view(auto_rotate=False)
        view.advance(1.0)
        self.assertEqual(view.azimuth, 0.0)

    def test_azimuth_stays_wrapped(self):
        view = make_view(auto_rotate=True)
        for _ in range(500):
            view.advance(0.5)
        self.assertGreaterEqual(view.azimuth, 0.0)
        self.assertLess(view.azimuth, math.tau)


class CollectTest(unittest.TestCase):
    def test_every_item_lands_inside_the_plot_area(self):
        """Nothing may be drawn over the HUD rows or off the screen."""
        view = make_view()
        for elevation in (0.0, 0.55, MAX_ELEVATION, -MAX_ELEVATION):
            for sim_days in (0.0, 1e4, 1e7):
                view.elevation = elevation
                view.sim_days = sim_days
                with self.subTest(elevation=elevation, sim_days=sim_days):
                    items, labels = view.collect(WIDTH, HEIGHT)
                    for _, column, row, text, _ in items + labels:
                        self.assertGreaterEqual(row, HEADER_ROWS)
                        self.assertLess(row, HEIGHT - FOOTER_ROWS)
                        self.assertGreaterEqual(column, 0)
                        self.assertLess(column + len(text), WIDTH + 1)

    def test_the_inlined_trail_transform_matches_the_library(self):
        """collect() inlines rotate_point + project for speed on iSH.

        This is the guard against the two copies drifting apart: recompute
        every trail point through the library functions and require the
        exact same cells, at several camera angles and terminal sizes.

        Trails are isolated by differencing a trails-on frame against a
        trails-off one rather than by matching on the glyph -- Mercury
        draws with the same character as a trail dot.
        """
        view = make_view(show_labels=False, trail_samples=24)
        for width, height in ((80, 24), (40, 12), (200, 50)):
            for azimuth, elevation in ((0.0, 0.55), (1.3, 0.0), (4.2, 1.2),
                                       (2.0, -0.9), (0.0, MAX_ELEVATION)):
                view.azimuth, view.elevation = azimuth, elevation
                plot_height = height - HEADER_ROWS - FOOTER_ROWS
                scale = (
                    fit_scale(view.max_radius, width, plot_height,
                              flatten=disc_flatten(elevation))
                    / view.headroom
                    * view.zoom
                )
                trig = camera_trig(azimuth, elevation)
                expected = Counter()
                for ring in view.rings:
                    for point in ring:
                        right, depth, up = rotate_point(*point, trig)
                        placed = project(right, depth, up, width, plot_height,
                                         scale, DEFAULT_FOCAL_LENGTH)
                        if placed is None:
                            continue
                        column, row, _ = placed
                        column, row = round(column), round(row)
                        if 0 <= column < width and 0 <= row < plot_height:
                            expected[(depth, column, row + HEADER_ROWS)] += 1

                view.show_trails = False
                without = Counter(
                    (d, c, r) for d, c, r, _, _ in view.collect(width, height)[0]
                )
                view.show_trails = True
                with_trails = Counter(
                    (d, c, r) for d, c, r, _, _ in view.collect(width, height)[0]
                )
                with self.subTest(size=(width, height), azimuth=azimuth,
                                  elevation=elevation):
                    self.assertEqual(with_trails - without, expected)

    def test_each_layer_is_sorted_farthest_first(self):
        """Painter's algorithm, within the trail layer and the body layer."""
        view = make_view(elevation=0.4)
        items, labels = view.collect(WIDTH, HEIGHT)
        bodies = len(PLANETS) + 1
        trail_depths = [depth for depth, _, _, _, _ in items[:-bodies]]
        body_depths = [depth for depth, _, _, _, _ in items[-bodies:]]
        label_depths = [depth for depth, _, _, _, _ in labels]
        for depths in (trail_depths, body_depths, label_depths):
            self.assertEqual(depths, sorted(depths, reverse=True))

    def test_bodies_are_drawn_after_every_trail(self):
        """Regression: a dim ring dot a hair nearer used to erase Jupiter."""
        view = make_view(show_trails=True, show_labels=False, elevation=0.4)
        items, _ = view.collect(WIDTH, HEIGHT)
        bodies = len(PLANETS) + 1
        drawn_last = {(c, r) for _, c, r, _, _ in items[-bodies:]}
        # Every body occupies a cell that nothing later overwrites.
        self.assertEqual(len(items[-bodies:]), bodies)
        for index, (_, column, row, _, _) in enumerate(items):
            if index < len(items) - bodies:
                continue
            self.assertIn((column, row), drawn_last)

    def test_trails_can_be_turned_off(self):
        view = make_view(show_trails=True, show_labels=False)
        with_trails = len(view.collect(WIDTH, HEIGHT)[0])
        view.show_trails = False
        without_trails = len(view.collect(WIDTH, HEIGHT)[0])
        self.assertLess(without_trails, with_trails)

    def test_labels_can_be_turned_off(self):
        view = make_view(show_trails=False, show_labels=True)
        self.assertTrue(view.collect(WIDTH, HEIGHT)[1])
        view.show_labels = False
        self.assertFalse(view.collect(WIDTH, HEIGHT)[1])

    def test_crowded_labels_are_culled_rather_than_overprinted(self):
        """Regression: Venus/Mercury/Mars ran together as "VenuMercuryars"."""
        view = make_view(show_trails=False, show_labels=True, elevation=0.55)
        _, labels = view.collect(WIDTH, HEIGHT)
        occupied = set()
        for _, column, row, text, _ in labels:
            cells = {(row, span) for span in range(column, column + len(text))}
            self.assertTrue(occupied.isdisjoint(cells), f"{text} overlaps a label")
            occupied |= cells

    def test_culling_keeps_the_nearer_label(self):
        view = make_view(show_labels=True)
        labels = [
            (5.0, 10, 4, "Far", 0),
            (-5.0, 12, 4, "Near", 0),
        ]
        _cull_overlapping(labels)
        self.assertEqual([text for _, _, _, text, _ in labels], ["Near"])

    def test_culling_leaves_separated_labels_alone(self):
        labels = [(5.0, 10, 4, "Far", 0), (-5.0, 40, 9, "Near", 0)]
        _cull_overlapping(labels)
        self.assertEqual(len(labels), 2)

    def test_labels_are_kept_out_of_the_depth_pass(self):
        """Regression: a nearer trail dot used to overwrite letters mid-word."""
        view = make_view(show_trails=True, show_labels=True)
        items, labels = view.collect(WIDTH, HEIGHT)
        self.assertTrue(labels)
        for _, _, _, text, _ in items:
            self.assertEqual(len(text), 1)
        self.assertTrue(
            {text for _, _, _, text, _ in labels}
            <= {planet.name for planet in PLANETS}
        )

    def test_the_draw_list_is_reused_not_reallocated(self):
        """Per-frame allocation is the thing to avoid on an emulated CPU."""
        view = make_view()
        first_items, first_labels = view.collect(WIDTH, HEIGHT)
        view.sim_days = 500.0
        again_items, again_labels = view.collect(WIDTH, HEIGHT)
        self.assertIs(again_items, first_items)
        self.assertIs(again_labels, first_labels)

    def test_planets_move_between_frames(self):
        view = make_view(show_trails=False, show_labels=False, auto_rotate=False)
        before = [(c, r) for _, c, r, _, _ in view.collect(WIDTH, HEIGHT)[0]]
        view.advance(5.0)
        after = [(c, r) for _, c, r, _, _ in view.collect(WIDTH, HEIGHT)[0]]
        self.assertNotEqual(before, after)

    def test_no_planet_is_ever_clipped_off_screen(self):
        """Perspective headroom and the disc fit earn their keep together.

        Clipping is silent -- a projected point outside the frame is just
        dropped -- so the guard is that all eight planets plus the Sun
        make it into the draw list at every size and camera angle.
        """
        view = make_view(show_labels=False, show_trails=False)
        expected = len(PLANETS) + 1
        for width, height in ((24, 8), (40, 12), (80, 24), (200, 50), (30, 40)):
            for elevation in (0.0, 0.3, 0.55, 1.0, MAX_ELEVATION, -0.8):
                for azimuth in (0.0, 1.3, 4.2):
                    view.elevation, view.azimuth = elevation, azimuth
                    with self.subTest(size=(width, height), elevation=elevation):
                        items, _ = view.collect(width, height)
                        self.assertEqual(len(items), expected)

    def test_ascii_mode_emits_only_ascii(self):
        view = make_view(ascii_only=True)
        items, labels = view.collect(WIDTH, HEIGHT)
        for _, _, _, text, _ in items + labels:
            text.encode("ascii")  # raises if a Unicode glyph leaked through


class GlyphTest(unittest.TestCase):
    def test_no_planet_shares_the_trail_glyph(self):
        """Regression: Mercury drew as '.', indistinguishable from its ring."""
        for ascii_only in (False, True):
            view = make_view(ascii_only=ascii_only)
            with self.subTest(ascii_only=ascii_only):
                self.assertNotIn(view.trail_glyph, view.glyphs)
                self.assertNotEqual(view.sun_glyph, view.trail_glyph)

    def test_every_planet_has_a_single_cell_glyph(self):
        for ascii_only in (False, True):
            view = make_view(ascii_only=ascii_only)
            for glyph in view.glyphs:
                with self.subTest(ascii_only=ascii_only, glyph=glyph):
                    self.assertEqual(len(glyph), 1)


class ArgumentTest(unittest.TestCase):
    def test_defaults(self):
        options = parse_args([])
        self.assertEqual(options.days_per_second, DEFAULT_DAYS_PER_SECOND)
        self.assertFalse(options.ascii)
        self.assertFalse(options.no_trails)

    def test_flags_are_parsed(self):
        options = parse_args(
            ["--days-per-second", "5", "--orbit-samples", "12", "--ascii",
             "--no-trails", "--no-auto-rotate"]
        )
        self.assertEqual(options.days_per_second, 5.0)
        self.assertEqual(options.orbit_samples, 12)
        self.assertTrue(options.ascii)
        self.assertTrue(options.no_trails)
        self.assertTrue(options.no_auto_rotate)

    def test_startup_flags_reach_the_view(self):
        view = make_view(trail_samples=12)
        self.assertEqual(len(view.rings), len(PLANETS))
        self.assertTrue(all(len(ring) == 12 for ring in view.rings))


if __name__ == "__main__":
    unittest.main()
