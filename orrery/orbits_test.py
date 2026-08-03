"""Unit tests for the orbital math in //orrery:orrery."""

from __future__ import annotations

import math
import unittest

from orrery.bodies import PLANETS
from orrery.orbits import (
    TAU,
    compress,
    display_position,
    orbit_ring,
    orbital_angle,
    position_at,
    system_radius,
)

EARTH = next(planet for planet in PLANETS if planet.name == "Earth")
MERCURY = next(planet for planet in PLANETS if planet.name == "Mercury")


def radius_of(point: tuple[float, float, float]) -> float:
    x, y, z = point
    return math.sqrt(x * x + y * y + z * z)


class OrbitalAngleTest(unittest.TestCase):
    def test_angle_at_epoch_is_mean_longitude(self):
        """At t=0 a body sits at exactly its J2000 mean longitude."""
        for planet in PLANETS:
            with self.subTest(planet=planet.name):
                self.assertAlmostEqual(
                    orbital_angle(planet.period_days, planet.epoch_longitude_deg, 0.0),
                    math.radians(planet.epoch_longitude_deg) % TAU,
                    places=12,
                )

    def test_quarter_period_advances_ninety_degrees(self):
        start = orbital_angle(100.0, 0.0, 0.0)
        quarter = orbital_angle(100.0, 0.0, 25.0)
        self.assertAlmostEqual(quarter - start, TAU / 4, places=12)

    def test_angle_is_wrapped_even_for_negative_times(self):
        angle = orbital_angle(365.256, 100.464, -5000.0)
        self.assertGreaterEqual(angle, 0.0)
        self.assertLess(angle, TAU)

    def test_non_positive_period_is_rejected(self):
        for period in (0.0, -365.0):
            with self.subTest(period=period):
                with self.assertRaises(ValueError):
                    orbital_angle(period, 0.0, 1.0)


class PositionTest(unittest.TestCase):
    def test_full_period_returns_to_start(self):
        """One sidereal period later, every planet is back where it began."""
        for planet in PLANETS:
            with self.subTest(planet=planet.name):
                start = position_at(
                    planet.semi_major_axis_au,
                    planet.period_days,
                    planet.inclination_deg,
                    planet.epoch_longitude_deg,
                    0.0,
                )
                lap = position_at(
                    planet.semi_major_axis_au,
                    planet.period_days,
                    planet.inclination_deg,
                    planet.epoch_longitude_deg,
                    planet.period_days,
                )
                for axis, (a, b) in enumerate(zip(start, lap)):
                    self.assertAlmostEqual(a, b, places=9, msg=f"axis {axis}")

    def test_half_period_is_antipodal(self):
        half = position_at(1.0, 365.256, 0.0, 0.0, 365.256 / 2)
        self.assertAlmostEqual(half[0], -1.0, places=9)
        self.assertAlmostEqual(half[1], 0.0, places=9)

    def test_earth_at_epoch_has_its_documented_phase(self):
        """Earth has zero inclination, so its phase is a plain atan2."""
        x, y, z = position_at(
            EARTH.semi_major_axis_au,
            EARTH.period_days,
            EARTH.inclination_deg,
            EARTH.epoch_longitude_deg,
            0.0,
        )
        self.assertAlmostEqual(z, 0.0, places=12)
        self.assertAlmostEqual(
            math.atan2(y, x) % TAU,
            math.radians(EARTH.epoch_longitude_deg) % TAU,
            places=9,
        )

    def test_distance_from_sun_is_the_semi_major_axis(self):
        """Circular orbits: radius is constant across the whole period."""
        for planet in PLANETS:
            for fraction in (0.0, 0.13, 0.5, 0.77, 1.0):
                with self.subTest(planet=planet.name, fraction=fraction):
                    point = position_at(
                        planet.semi_major_axis_au,
                        planet.period_days,
                        planet.inclination_deg,
                        planet.epoch_longitude_deg,
                        planet.period_days * fraction,
                    )
                    self.assertAlmostEqual(
                        radius_of(point), planet.semi_major_axis_au, places=9
                    )

    def test_inclination_lifts_the_orbit_out_of_the_ecliptic(self):
        """Peak |z| over an orbit is a*sin(i) -- and zero for Earth."""
        peak = max(
            abs(
                position_at(
                    MERCURY.semi_major_axis_au,
                    MERCURY.period_days,
                    MERCURY.inclination_deg,
                    MERCURY.epoch_longitude_deg,
                    MERCURY.period_days * step / 720.0,
                )[2]
            )
            for step in range(720)
        )
        expected = MERCURY.semi_major_axis_au * math.sin(
            math.radians(MERCURY.inclination_deg)
        )
        self.assertAlmostEqual(peak, expected, places=4)

    def test_zero_inclination_stays_in_the_plane(self):
        for step in range(24):
            point = position_at(1.0, 365.256, 0.0, 100.464, step * 15.0)
            self.assertAlmostEqual(point[2], 0.0, places=12)


class CompressionTest(unittest.TestCase):
    def test_origin_is_fixed(self):
        self.assertEqual(compress((0.0, 0.0, 0.0)), (0.0, 0.0, 0.0))

    def test_magnitude_follows_the_exponent(self):
        point = (3.0, 4.0, 0.0)  # radius 5
        self.assertAlmostEqual(radius_of(compress(point, 0.5)), 5.0**0.5, places=12)
        self.assertAlmostEqual(radius_of(compress(point, 1.0)), 5.0, places=12)

    def test_direction_is_preserved(self):
        point = (1.0, -2.0, 0.5)
        compressed = compress(point)
        original_length = radius_of(point)
        compressed_length = radius_of(compressed)
        for axis in range(3):
            self.assertAlmostEqual(
                compressed[axis] / compressed_length,
                point[axis] / original_length,
                places=12,
            )

    def test_planet_ordering_survives_compression(self):
        """No planet may be squeezed inside a closer planet's orbit."""
        radii = [system_radius(planet.semi_major_axis_au) for planet in PLANETS]
        self.assertEqual(radii, sorted(radii))
        self.assertLess(radii[-1] / radii[0], 10.0)

    def test_display_position_is_compressed_position(self):
        args = (
            EARTH.semi_major_axis_au,
            EARTH.period_days,
            EARTH.inclination_deg,
            EARTH.epoch_longitude_deg,
            123.0,
        )
        self.assertEqual(display_position(*args), compress(position_at(*args)))


class OrbitRingTest(unittest.TestCase):
    def test_sample_count_is_honoured(self):
        self.assertEqual(len(orbit_ring(1.0, 0.0, samples=16)), 16)

    def test_every_sample_sits_on_the_orbit(self):
        expected = system_radius(EARTH.semi_major_axis_au)
        for point in orbit_ring(EARTH.semi_major_axis_au, EARTH.inclination_deg, 32):
            self.assertAlmostEqual(radius_of(point), expected, places=9)

    def test_ring_starts_on_the_line_of_nodes(self):
        first = orbit_ring(4.0, 30.0, samples=8)[0]
        self.assertAlmostEqual(first[0], system_radius(4.0), places=9)
        self.assertAlmostEqual(first[1], 0.0, places=9)
        self.assertAlmostEqual(first[2], 0.0, places=9)

    def test_ring_matches_the_planet_it_belongs_to(self):
        """A sample is where the planet is at the matching orbital phase."""
        samples = 8
        ring = orbit_ring(EARTH.semi_major_axis_au, EARTH.inclination_deg, samples)
        for index, point in enumerate(ring):
            with self.subTest(index=index):
                moment = display_position(
                    EARTH.semi_major_axis_au,
                    EARTH.period_days,
                    EARTH.inclination_deg,
                    0.0,  # epoch longitude 0 lines the phase up with the ring
                    EARTH.period_days * index / samples,
                )
                for axis in range(3):
                    self.assertAlmostEqual(point[axis], moment[axis], places=9)

    def test_degenerate_sample_count_is_rejected(self):
        with self.assertRaises(ValueError):
            orbit_ring(1.0, 0.0, samples=2)


class PlanetDataTest(unittest.TestCase):
    def test_all_eight_planets_are_present_and_ordered(self):
        self.assertEqual(
            [planet.name for planet in PLANETS],
            [
                "Mercury",
                "Venus",
                "Earth",
                "Mars",
                "Jupiter",
                "Saturn",
                "Uranus",
                "Neptune",
            ],
        )
        axes = [planet.semi_major_axis_au for planet in PLANETS]
        self.assertEqual(axes, sorted(axes))

    def test_elements_are_physically_sane(self):
        for planet in PLANETS:
            with self.subTest(planet=planet.name):
                self.assertGreater(planet.semi_major_axis_au, 0.0)
                self.assertGreater(planet.period_days, 0.0)
                self.assertGreaterEqual(planet.inclination_deg, 0.0)
                self.assertLess(planet.inclination_deg, 90.0)
                self.assertEqual(len(planet.ascii_glyph), 1)

    def test_periods_obey_keplers_third_law(self):
        """P^2 / a^3 is the same constant for every planet (in AU-years)."""
        constants = [
            (planet.period_days / 365.256) ** 2 / planet.semi_major_axis_au**3
            for planet in PLANETS
        ]
        for constant in constants:
            self.assertAlmostEqual(constant, 1.0, places=2)


if __name__ == "__main__":
    unittest.main()
