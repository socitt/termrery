# termrery

A real-time 3-D ASCII solar system orrery that runs entirely in a terminal, via
Python's `curses`. Eight planets on real orbital elements, a rotating camera,
perspective projection, and painter's-algorithm depth sorting — no dependencies
beyond the standard library.

Built to run on **iSH** (Alpine Linux under x86 emulation on an iPhone), so the
render loop is deliberately cheap: see [Performance knobs](#performance-knobs).

## Running it

```sh
python3 -m cli.render              # from the repo root
python3 -m cli.render --ascii      # plain ASCII glyphs, no Unicode
python3 -m cli.render --help       # all flags
```

## Controls

| Key | Action |
| --- | --- |
| `q` | Quit |
| `space` | Pause / resume simulated time |
| `+` / `-` | Speed up / slow down (x1/64 … x4096) |
| `←` `→` | Rotate camera azimuth (turns off auto-rotate) |
| `↑` `↓` | Raise / lower camera elevation |
| `a` | Toggle auto-rotate |
| `o` | Toggle orbit-ring trails |
| `l` | Toggle planet labels |
| `[` `]` | Zoom out / in |
| `r` | Reset view (azimuth, elevation, zoom, auto-rotate) |

The camera keeps orbiting on its own until you touch `←`/`→` or press `a`.

## Project structure

The repo is [lirk](https://pypi.org/project/lirk/)-managed. `.lirk-root` at the
repo root marks the resolution point for all `//`-labels; **it must exist**, or
lirk silently resolves labels against the wrong directory.

```
.lirk-root            repo root marker (empty config = everything is in scope)
orrery/               pure simulation logic — no curses, fully unit-testable
  BUILD.lirk            //orrery:orrery (library), //orrery:orrery_test (test)
  bodies.py             J2000 orbital elements for Mercury–Neptune
  orbits.py             3-D position from (a, period, inclination, t)
  camera.py             camera rotation + perspective projection
  orbits_test.py        unittest coverage for the orbital math
  camera_test.py        unittest coverage for rotation/projection
cli/                  terminal front end — the only package that imports curses
  BUILD.lirk            //cli:cli (library), //cli:cli_test (test)
  render.py             curses render/input loop, argument parsing
  render_test.py        headless tests for the state machine and frame assembly
```

The split is the point: **`orrery/` never imports `curses`**, so all the
geometry can be tested headlessly, and `cli/` owns the terminal, the clock, and
the keyboard and nothing else.

### Build and test

```sh
lirk build //...      # validate every target
lirk test //...       # run the math tests
```

[docs/lirk-notes.md](docs/lirk-notes.md) records how the build is declared,
what lirk caught for us, and feedback on the tool.

## How it works

- **Orbits** are circles of radius *a* tilted by the body's inclination —
  eccentricity is ignored (Mercury's 0.206 is the worst case, a few percent of
  the orbit radius, invisible at one-character resolution) so a position is a
  closed form with no Kepler-equation iteration per frame.
- **Radial compression** plots each body at `r ** DISTANCE_EXPONENT` (0.5).
  True scale puts Neptune 78x farther out than Mercury, which on a phone screen
  either collapses the inner system into the Sun or pushes the outer planets off
  screen. The transform is monotonic, so no planet is ever squeezed inside a
  closer planet's orbit.
- **Camera** rotates world space into `(right, depth, up)` by azimuth then
  elevation, so `depth` is exactly the painter's-algorithm sort key.
- **Projection** is `focal_length / (focal_length + depth)`, with the horizontal
  axis multiplied by `CHAR_ASPECT` (2.0) because terminal cells are about twice
  as tall as they are wide — without it every circular orbit renders as an
  ellipse squashed horizontally.
- **Depth sort** is a painter's pass in three layers: orbit trails
  farthest-first, then the Sun and planets farthest-first, then labels. A nearer
  planet occludes a farther one, but no planet is ever erased by a faint ring
  dot, and a label — which spans many columns while sorting as a single point —
  can't be punched full of holes by trails crossing it. Labels that would
  collide are dropped, nearest planet keeping the space.
- **Fitting** treats the system as the disc it nearly is rather than a sphere:
  seen from 32° up it is barely half as tall as it is wide, so fitting it round
  would waste most of the terminal. The scale is then divided by a perspective
  headroom factor so the near edge of Neptune's orbit stays on screen at every
  camera angle.

## Performance knobs

iSH emulates x86 on ARM, so every bytecode op costs several times what it does
natively. The constants worth tuning, in the order to reach for them:

| Constant | Where | Default | Effect |
| --- | --- | --- | --- |
| `ORBIT_SAMPLES` | `orrery/orbits.py` | 32 | Points per orbit ring; the dominant per-frame cost (8 planets x 32 = 256 transforms). Halve it first. Also settable with `--orbit-samples`. |
| `FRAME_INTERVAL_MS` | `cli/render.py` | 40 | Frame pacing *and* the curses input timeout, so it also bounds input latency. 30ms is smoother, 50ms is cheaper. |
| `DEFAULT_DAYS_PER_SECOND` | `cli/render.py` | 20 | Simulated days per real second at x1. Also settable with `--days-per-second`. |
| `DISTANCE_EXPONENT` | `orrery/orbits.py` | 0.5 | Radial compression; 1.0 is true scale. |
| `DEFAULT_FOCAL_LENGTH` | `orrery/camera.py` | 30 | Larger is flatter/more orthographic; smaller exaggerates depth. |

Measured on iSH at 80x24, complete frames (transform + curses draw + refresh)
against the 40ms budget `FRAME_INTERVAL_MS` allows:

| `--orbit-samples` | 16 | 24 | 32 (default) | 48 |
| --- | --- | --- | --- | --- |
| ms/frame | 12.0 | 15.4 | 15.8 | 21.3 |

Beyond the constants, the loop avoids per-frame allocation: orbit rings are
sampled once at startup and only re-rotated, the draw list is cleared and
refilled rather than rebuilt, the camera's trig terms are computed once per
frame instead of once per point, and the loop is paced by curses' own input
timeout so there is no separate sleep. The trail loop additionally inlines
`rotate_point` and `project` — trail points are ~95% of the frame's transforms,
and the call overhead plus two intermediate tuples per point cost more than the
arithmetic. It is the one place the math is duplicated, and a test pins it to
`camera.py` so the copies cannot drift.
