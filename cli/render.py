"""Curses render and input loop for the terminal orrery.

All the geometry comes from //orrery; this module owns the terminal,
the clock, and the keyboard, and nothing else.

Performance notes, because the target is iSH -- x86 emulated on an
iPhone's ARM core, where a Python bytecode op costs several times what
it does natively:

  * The loop is paced by curses' own input timeout (FRAME_INTERVAL_MS),
    so there is no separate sleep and no wasted wakeup.
  * Orbit rings are time-independent, so they are sampled once at
    startup and only re-rotated per frame.
  * The per-frame draw list is a single list that is cleared and refilled
    rather than rebuilt, and the camera's trig terms are computed once
    per frame instead of once per point.
  * Attribute lookups that run per point (curses functions, planet
    fields) are hoisted into locals before the inner loops.
"""

from __future__ import annotations

import argparse
import curses
import locale
import math
import sys
import time
import traceback

from orrery.bodies import PLANETS, SUN_ASCII_GLYPH, SUN_COLOR, SUN_GLYPH
from orrery.camera import (
    CHAR_ASPECT,
    DEFAULT_FOCAL_LENGTH,
    NEAR_PLANE_EPSILON,
    camera_trig,
    disc_flatten,
    fit_scale,
    perspective_headroom,
    project,
    rotate_point,
)
from orrery.orbits import ORBIT_SAMPLES, display_position, orbit_ring, system_radius

# ---------------------------------------------------------------------
# Tunable constants. The first three are the ones to reach for if the
# frame rate disappoints on an emulated CPU.
# ---------------------------------------------------------------------

# Frame pacing, in milliseconds: also the curses input timeout, so it is
# the upper bound on input latency. 40ms is 25fps; 30ms is smoother and
# 50ms is cheaper. Below ~25ms iSH spends more time in the interpreter
# than it saves in smoothness.
FRAME_INTERVAL_MS = 40

# Points per orbit ring. The dominant per-frame cost: every sample is
# rotated, projected, and clipped on every frame. Halve it before
# touching anything else -- see the measurements in orrery/orbits.py.
TRAIL_SAMPLES = ORBIT_SAMPLES

# Simulated days per real second at speed multiplier 1.0. Earth's year
# takes about 18 seconds at this rate; Neptune's takes 50 minutes.
DEFAULT_DAYS_PER_SECOND = 20.0

# Camera auto-rotation, radians of azimuth per real second.
AUTO_ROTATE_RATE = 0.25

# Radians per arrow-key press.
MANUAL_ROTATE_STEP = 0.08

# Milliseconds curses may wait, mid-drain, for the rest of an escape
# sequence. Arrow keys arrive as ESC [ A, and draining with nodelay(True)
# can catch the bare ESC before the rest lands: ncurses then reports 27
# followed by a stray '['. Giving it a few milliseconds lets it assemble
# the real KEY_* code instead.
ESCAPE_ASSEMBLY_MS = 8

# Elevation is clamped just inside straight-down/straight-up: at exactly
# +-pi/2 the azimuth control stops having a visible effect.
MAX_ELEVATION = math.pi / 2 - 0.01

DEFAULT_ELEVATION = 0.55
DEFAULT_AZIMUTH = 0.0
SPEED_STEP = 1.5
MIN_SPEED = 1 / 64
MAX_SPEED = 4096.0
ZOOM_STEP = 1.15
MIN_ZOOM = 0.2
MAX_ZOOM = 8.0

TRAIL_GLYPH = "·"
TRAIL_ASCII_GLYPH = "."

MIN_WIDTH = 24
MIN_HEIGHT = 8

# Reserved rows: title at the top, help at the bottom.
HEADER_ROWS = 1
FOOTER_ROWS = 1

COLOR_NAMES = {
    "black": curses.COLOR_BLACK,
    "red": curses.COLOR_RED,
    "green": curses.COLOR_GREEN,
    "yellow": curses.COLOR_YELLOW,
    "blue": curses.COLOR_BLUE,
    "magenta": curses.COLOR_MAGENTA,
    "cyan": curses.COLOR_CYAN,
    "white": curses.COLOR_WHITE,
}

# Days from the Unix epoch to J2000.0 (2000-01-01 12:00 TT), so the HUD
# can report a calendar year without pulling in datetime arithmetic.
J2000_YEAR = 2000.0
DAYS_PER_YEAR = 365.25


class Orrery:
    """Mutable view state plus the per-frame draw list it reuses."""

    def __init__(self, days_per_second: float, ascii_only: bool, trail_samples: int):
        self.days_per_second = days_per_second
        self.ascii_only = ascii_only
        self.trail_samples = trail_samples

        self.sim_days = 0.0
        self.speed = 1.0
        self.paused = False
        self.azimuth = DEFAULT_AZIMUTH
        self.elevation = DEFAULT_ELEVATION
        self.auto_rotate = True
        self.show_trails = True
        self.show_labels = True
        self.zoom = 1.0
        self.running = True

        self.sun_glyph = SUN_ASCII_GLYPH if ascii_only else SUN_GLYPH
        self.trail_glyph = TRAIL_ASCII_GLYPH if ascii_only else TRAIL_GLYPH
        self.glyphs = tuple(
            planet.ascii_glyph if ascii_only else planet.glyph for planet in PLANETS
        )

        # Sampled once: a ring's shape never changes, only the camera does.
        self.rings = tuple(
            orbit_ring(planet.semi_major_axis_au, planet.inclination_deg, trail_samples)
            for planet in PLANETS
        )
        self.max_radius = max(
            system_radius(planet.semi_major_axis_au) for planet in PLANETS
        )
        self.headroom = perspective_headroom(self.max_radius, DEFAULT_FOCAL_LENGTH)

        # Filled per frame with (depth, column, row, glyph, attributes).
        self._items: list[tuple[float, int, int, str, int]] = []
        # The Sun and planets, depth-sorted among themselves and appended
        # after the trails. Trails are a backdrop, not scene geometry you
        # can hide behind: sorting them together let a dim ring dot that
        # happened to be a fraction nearer erase Jupiter for a frame.
        self._bodies: list[tuple[float, int, int, str, int]] = []
        # Name tags, kept out of `_items` so the depth pass cannot punch
        # holes in them: a label spans many columns but sorts as a single
        # point, so any nearer trail dot crossing it used to overwrite a
        # character mid-word. They are drawn after, nearest last.
        self._labels: list[tuple[float, int, int, str, int]] = []

        self.pairs: dict[str, int] = {}

    # -- state transitions ---------------------------------------------

    def reset_view(self) -> None:
        self.azimuth = DEFAULT_AZIMUTH
        self.elevation = DEFAULT_ELEVATION
        self.zoom = 1.0
        self.auto_rotate = True

    def advance(self, elapsed: float) -> None:
        """Step simulated time and the auto-rotating camera by `elapsed` seconds."""
        if not self.paused:
            self.sim_days += elapsed * self.days_per_second * self.speed
        if self.auto_rotate:
            self.azimuth = (self.azimuth + AUTO_ROTATE_RATE * elapsed) % math.tau

    def handle_key(self, key: int) -> None:
        # ESC (27) is deliberately not a quit key: it is the first byte of
        # every arrow-key sequence, so binding it means a partially-read
        # arrow press kills the app.
        if key in (ord("q"), ord("Q")):
            self.running = False
        elif key == ord(" "):
            self.paused = not self.paused
        elif key in (ord("+"), ord("=")):
            self.speed = min(self.speed * SPEED_STEP, MAX_SPEED)
        elif key in (ord("-"), ord("_")):
            self.speed = max(self.speed / SPEED_STEP, MIN_SPEED)
        elif key == curses.KEY_LEFT:
            self.auto_rotate = False
            self.azimuth = (self.azimuth - MANUAL_ROTATE_STEP) % math.tau
        elif key == curses.KEY_RIGHT:
            self.auto_rotate = False
            self.azimuth = (self.azimuth + MANUAL_ROTATE_STEP) % math.tau
        elif key == curses.KEY_UP:
            self.elevation = min(self.elevation + MANUAL_ROTATE_STEP, MAX_ELEVATION)
        elif key == curses.KEY_DOWN:
            self.elevation = max(self.elevation - MANUAL_ROTATE_STEP, -MAX_ELEVATION)
        elif key in (ord("a"), ord("A")):
            self.auto_rotate = not self.auto_rotate
        elif key in (ord("o"), ord("O")):
            self.show_trails = not self.show_trails
        elif key in (ord("l"), ord("L")):
            self.show_labels = not self.show_labels
        elif key == ord("]"):
            self.zoom = min(self.zoom * ZOOM_STEP, MAX_ZOOM)
        elif key == ord("["):
            self.zoom = max(self.zoom / ZOOM_STEP, MIN_ZOOM)
        elif key in (ord("r"), ord("R")):
            self.reset_view()

    # -- drawing -------------------------------------------------------

    def init_colors(self) -> None:
        """Allocate one color pair per distinct body color, plus the trail."""
        if not curses.has_colors():
            return
        curses.start_color()
        try:
            curses.use_default_colors()
            background = -1
        except curses.error:
            background = curses.COLOR_BLACK

        wanted = [SUN_COLOR] + [planet.color for planet in PLANETS] + ["white"]
        index = 1
        for name in wanted:
            if name in self.pairs:
                continue
            curses.init_pair(index, COLOR_NAMES[name], background)
            self.pairs[name] = index
            index += 1

    def attributes_for(self, color: str, extra: int = 0) -> int:
        pair = self.pairs.get(color)
        return (curses.color_pair(pair) if pair else 0) | extra

    def collect(
        self, width: int, height: int
    ) -> tuple[
        list[tuple[float, int, int, str, int]],
        list[tuple[float, int, int, str, int]],
    ]:
        """Build the frame's draw lists: (geometry, labels), in draw order.

        Geometry comes back as three layers concatenated: orbit trails
        farthest-first, then the Sun and planets farthest-first, so a
        nearer planet occludes a farther one but no planet is ever erased
        by a faint ring dot. Labels are screen annotations rather than
        scene geometry, so they come back separately and are drawn last.
        """
        items = self._items
        items.clear()
        bodies = self._bodies
        bodies.clear()
        labels = self._labels
        labels.clear()

        plot_height = height - HEADER_ROWS - FOOTER_ROWS
        row_offset = HEADER_ROWS
        # fit_scale sizes the system as if it were flat; dividing by the
        # headroom pays for the magnification perspective then applies to
        # whatever has swung toward the viewer, so the outermost orbit
        # stays on screen at every camera angle instead of only edge-on.
        scale = (
            fit_scale(
                self.max_radius,
                width,
                plot_height,
                flatten=disc_flatten(self.elevation),
            )
            / self.headroom
            * self.zoom
        )
        trig = camera_trig(self.azimuth, self.elevation)

        # Hoisted: these are read once per point, hundreds of times a frame.
        rotate = rotate_point
        project_point = project
        append = items.append
        add_body = bodies.append
        focal = DEFAULT_FOCAL_LENGTH
        sim_days = self.sim_days

        if self.show_trails:
            trail_glyph = self.trail_glyph
            trail_attributes = self.attributes_for("white", curses.A_DIM)
            # This is rotate_point + project inlined, and it is the only
            # place in the program that duplicates them. Trail points are
            # ~95% of the frame's transforms, and on iSH the call overhead
            # and the two intermediate tuples cost more than the
            # arithmetic; `test_the_inlined_trail_transform_matches_the_library`
            # pins this to camera.py so the two cannot drift.
            sin_az, cos_az, sin_el, cos_el = trig
            center_column = (width - 1) * 0.5
            center_row = (plot_height - 1) * 0.5
            column_scale = scale * CHAR_ASPECT
            round_ = round
            for ring in self.rings:
                for x, y, z in ring:
                    planar = x * sin_az + y * cos_az
                    depth = planar * cos_el - z * sin_el
                    denominator = focal + depth
                    if denominator <= NEAR_PLANE_EPSILON:
                        continue
                    foreshortening = focal / denominator
                    column = round_(
                        center_column
                        + (x * cos_az - y * sin_az) * column_scale * foreshortening
                    )
                    if column < 0 or column >= width:
                        continue
                    row = round_(
                        center_row
                        - (planar * sin_el + z * cos_el) * scale * foreshortening
                    )
                    if row < 0 or row >= plot_height:
                        continue
                    append(
                        (depth, column, row + row_offset, trail_glyph, trail_attributes)
                    )

        # The Sun sits at the origin, so it needs no orbital elements.
        right, depth, up = rotate(0.0, 0.0, 0.0, trig)
        placed = project_point(right, depth, up, width, plot_height, scale, focal)
        if placed is not None:
            column, row, _ = placed
            column = round(column)
            row = round(row)
            if 0 <= column < width and 0 <= row < plot_height:
                add_body(
                    (
                        depth,
                        column,
                        row + row_offset,
                        self.sun_glyph,
                        self.attributes_for(SUN_COLOR, curses.A_BOLD),
                    )
                )

        label_room = self.show_labels
        for index, planet in enumerate(PLANETS):
            x, y, z = display_position(
                planet.semi_major_axis_au,
                planet.period_days,
                planet.inclination_deg,
                planet.epoch_longitude_deg,
                sim_days,
            )
            right, depth, up = rotate(x, y, z, trig)
            placed = project_point(right, depth, up, width, plot_height, scale, focal)
            if placed is None:
                continue
            column, row, _ = placed
            column = round(column)
            row = round(row)
            if not (0 <= column < width and 0 <= row < plot_height):
                continue
            attributes = self.attributes_for(planet.color, curses.A_BOLD)
            screen_row = row + row_offset
            add_body((depth, column, screen_row, self.glyphs[index], attributes))
            if label_room and column + 2 + len(planet.name) < width:
                labels.append(
                    (
                        depth,
                        column + 2,
                        screen_row,
                        planet.name,
                        self.attributes_for(planet.color, curses.A_DIM),
                    )
                )

        # Farthest first within each layer, so a nearer body overwrites
        # what is behind it, and the bodies layer overwrites the trails.
        items.sort(reverse=True)
        bodies.sort(reverse=True)
        items.extend(bodies)
        labels.sort(reverse=True)
        if len(labels) > 1:
            _cull_overlapping(labels)
        return items, labels


def _cull_overlapping(labels: list[tuple[float, int, int, str, int]]) -> None:
    """Drop labels that would collide, nearest planet keeping the space.

    The inner system is only a few characters wide at fit scale, so
    Venus, Mercury, and Mars otherwise overprint into one unreadable run
    of letters. Modifies `labels` in place, preserving its farthest-first
    draw order.

    Allocating here is fine: there are at most eight labels against the
    hundreds of trail points that dominate the frame, and the whole pass
    is skipped when labels are off.
    """
    claimed: set[tuple[int, int]] = set()
    kept = []
    for entry in reversed(labels):  # Nearest first, so it wins the space.
        _, column, row, text, _ = entry
        # One cell of padding each side, so neighbours do not read as one word.
        cells = [(row, span) for span in range(column - 1, column + len(text) + 1)]
        if claimed.isdisjoint(cells):
            claimed.update(cells)
            kept.append(entry)
    kept.reverse()
    labels[:] = kept


def _put(stdscr, row: int, column: int, text: str, attributes: int = 0) -> None:
    """addstr that tolerates the bottom-right cell and any clipping curses does.

    UnicodeEncodeError is swallowed alongside curses.error because a
    terminal whose locale encoding cannot represent the Unicode glyphs
    should lose a character, not the whole session. `_pick_glyph_set`
    tries to keep it from happening in the first place.
    """
    try:
        stdscr.addstr(row, column, text, attributes)
    except (curses.error, UnicodeEncodeError):
        pass


def _draw_hud(stdscr, view: Orrery, width: int, height: int) -> None:
    year = J2000_YEAR + view.sim_days / DAYS_PER_YEAR
    status = (
        f" year {year:9.2f} | {view.days_per_second * view.speed:8.1f} d/s"
        f" | x{view.speed:g}{' | PAUSED' if view.paused else ''}"
        f" | az {math.degrees(view.azimuth):5.0f} el {math.degrees(view.elevation):4.0f}"
        f"{' | auto' if view.auto_rotate else ''}"
    )
    _put(stdscr, 0, 0, status[: width - 1], curses.A_REVERSE)

    help_text = " q quit  space pause  -/+ speed  arrows rotate  a auto  o orbits  l labels  [ ] zoom  r reset"
    _put(stdscr, height - 1, 0, help_text[: width - 1], curses.A_DIM)


def _drain_input(stdscr, view: Orrery) -> None:
    """Consume the frame's keystrokes, then restore the pacing timeout.

    The first read is the frame's pacing wait; if it produced a key, the
    rest of the queue is taken with only a token wait, so held-down arrow
    keys turn the camera smoothly instead of one step per frame.

    That wait is ESCAPE_ASSEMBLY_MS rather than zero on purpose: with
    nodelay(True) ncurses cannot block to collect the tail of an escape
    sequence, so a held arrow key decays into bare ESCs and stray '['s.
    """
    key = stdscr.getch()
    if key == -1:
        return
    stdscr.timeout(ESCAPE_ASSEMBLY_MS)
    try:
        while key != -1:
            if key == curses.KEY_RESIZE:
                stdscr.clear()
            else:
                view.handle_key(key)
            key = stdscr.getch()
    finally:
        stdscr.timeout(FRAME_INTERVAL_MS)


def run(stdscr, view: Orrery) -> None:
    """The render/input loop. Returns when the user quits."""
    try:
        curses.curs_set(0)
    except curses.error:
        pass  # Some terminals cannot hide the cursor; not worth dying over.
    try:
        # Bounds how long a bare ESC is held waiting for a sequence tail.
        curses.set_escdelay(25)
    except (AttributeError, curses.error):
        pass  # set_escdelay is Python 3.9+; the default is merely slower.
    stdscr.nodelay(False)
    stdscr.timeout(FRAME_INTERVAL_MS)
    stdscr.keypad(True)
    view.init_colors()

    previous = time.monotonic()
    while view.running:
        now = time.monotonic()
        elapsed = now - previous
        previous = now
        view.advance(elapsed)

        height, width = stdscr.getmaxyx()
        stdscr.erase()
        if width < MIN_WIDTH or height < MIN_HEIGHT:
            _put(stdscr, 0, 0, f"need {MIN_WIDTH}x{MIN_HEIGHT}"[: max(width - 1, 0)])
        else:
            items, labels = view.collect(width, height)
            for _, column, row, text, attributes in items:
                _put(stdscr, row, column, text, attributes)
            for _, column, row, text, attributes in labels:
                _put(stdscr, row, column, text, attributes)
            _draw_hud(stdscr, view, width, height)
        stdscr.refresh()

        _drain_input(stdscr, view)


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="orrery",
        description="A real-time 3-D ASCII solar system in your terminal.",
    )
    parser.add_argument(
        "--days-per-second",
        type=float,
        default=DEFAULT_DAYS_PER_SECOND,
        help="simulated days per real second at speed x1 (default: %(default)s)",
    )
    parser.add_argument(
        "--orbit-samples",
        type=int,
        default=TRAIL_SAMPLES,
        help="points per orbit ring; lower is cheaper (default: %(default)s)",
    )
    parser.add_argument(
        "--ascii",
        action="store_true",
        help="use plain ASCII glyphs instead of Unicode",
    )
    parser.add_argument(
        "--no-trails",
        action="store_true",
        help="start with orbit rings hidden",
    )
    parser.add_argument(
        "--no-auto-rotate",
        action="store_true",
        help="start with the camera stationary",
    )
    return parser.parse_args(argv)


def terminal_is_unicode() -> bool:
    """Whether the locale encoding can carry the Unicode glyphs.

    iSH often starts in the C locale, where writing '☀' raises rather
    than drawing anything, so the glyph set is chosen from this instead
    of assumed.
    """
    encoding = locale.getpreferredencoding(False) or ""
    return "utf" in encoding.lower().replace("-", "")


def main(argv=None) -> int:
    options = parse_args(argv)
    if options.orbit_samples < 3:
        raise SystemExit("--orbit-samples must be at least 3")
    if options.days_per_second <= 0.0:
        raise SystemExit("--days-per-second must be positive")

    # curses needs the locale set before initscr to emit non-ASCII at all.
    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        pass  # musl rejects some locale names; fall back to ASCII below.

    view = Orrery(
        days_per_second=options.days_per_second,
        ascii_only=options.ascii or not terminal_is_unicode(),
        trail_samples=options.orbit_samples,
    )
    view.show_trails = not options.no_trails
    view.auto_rotate = not options.no_auto_rotate

    # curses.wrapper restores the terminal (cooked mode, cursor, keypad)
    # on the way out of *any* exception, so the traceback below is printed
    # to a sane terminal rather than a raw-mode one -- which is the whole
    # reason the loop is not driven by a bare initscr/endwin pair.
    try:
        curses.wrapper(run, view)
    except KeyboardInterrupt:
        pass
    except curses.error as exc:
        print(f"orrery: curses failed: {exc}", file=sys.stderr)
        print("Is TERM set correctly, and the terminal at least "
              f"{MIN_WIDTH}x{MIN_HEIGHT}?", file=sys.stderr)
        return 1
    except Exception:  # noqa: BLE001 -- last resort, terminal already restored
        traceback.print_exc()
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
