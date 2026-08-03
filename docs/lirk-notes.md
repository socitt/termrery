# Using lirk on termrery

Notes from building this project under [lirk](https://github.com/socitt/lirk)
0.1.0 — what we declared, what the tool caught for us, and what it didn't.

Everything below was checked against lirk 0.1.0 in a throwaway copy of this
repo, not recalled from the docs. Where a claim is about behaviour, it was
reproduced.

## What we declared

Two packages, four targets:

```
//orrery:orrery        library   bodies.py, camera.py, orbits.py
//orrery:orrery_test   test      orbits_test.py, camera_test.py   deps :orrery
//cli:cli              library   render.py                        deps //orrery:orrery
//cli:cli_test         test      render_test.py                   deps :cli
```

`BUILD.lirk` is TOML, one `[[target]]` array entry per target:

```toml
[[target]]
name = "cli"
type = "library"
srcs = ["__init__.py", "render.py"]
deps = ["//orrery:orrery"]
```

Both label forms work as expected: `:name` within a package, `//pkg:name`
across. `//...` is resolved against the repo root, not the working directory —
running `lirk build //...` from inside `cli/` still builds all four targets.

## Where it helped

**The library/test split had teeth.** The whole point of the layout is that
`orrery/` never imports curses so the geometry is testable headlessly. lirk
didn't enforce that (see below), but having `//orrery:orrery` as a target you
build separately from `//cli:cli` made the boundary something you look at every
time you touch the BUILD file, rather than a convention that quietly rots.

**Caching and propagation are correct.** Editing `orrery/orbits.py` rebuilt
exactly `//orrery:orrery`; editing `orrery/camera.py` and running `lirk build
//...` rebuilt all four targets, since everything depends on it transitively.
`--force` / `--rebuild` bypasses it. Over a session with a lot of small edits
this was consistently right, which is the part you actually rely on.

**Errors that fired, and were clear:**

| We did | lirk said |
| --- | --- |
| `type = "binary"` | `'type' must be one of ['library', 'test'], got 'binary'` |
| `src = [...]` (typo for `srcs`) | `unknown key(s): src` |
| Listed `ghost.py` in srcs, no such file | `FAIL //cli:cli: missing source file(s): ghost.py` |
| `deps = ["//orrery:nope"]` | `dependency '//orrery:nope' does not exist` |
| Made `//cli:cli` and `//orrery:orrery` depend on each other | `circular dependency: //cli:cli -> //orrery:orrery -> //cli:cli` |

All five are the errors you want: they name the file, the target, and the
offending value. The cycle message prints the actual path, which is the only
form of that error that's any use.

**Exit codes are right.** `lirk test //...` exits 1 on a failing test and 0 when
green, so it drops into CI or a git hook without a wrapper.

## Feedback

Ordered by how much they cost us.

### 1. `deps` are not checked against real imports

This is the big one. We deleted `deps = ["//orrery:orrery"]` from `//cli:cli`
entirely, leaving `deps = []`, while `cli/render.py` still did
`from orrery.camera import ...`. Both of these passed:

```
$ lirk build //cli:cli
  built  //cli:cli
lirk: OK
$ lirk test //cli:cli_test
  PASS   //cli:cli_test
lirk: OK
```

Because targets execute with the repo root on `sys.path`, Python resolves
`orrery.*` whether or not the edge is declared. So `deps` is documentation and
build ordering, not an enforced boundary — a declared graph can drift
arbitrarily far from the real import graph and nothing will say so. The failure
mode is silent and gets worse over time: you find out when you try to extract a
package and discover the dependency list was fiction.

The value a build tool adds over `python -m unittest` is largely *this* check.
Even a warning would help — a post-build pass parsing the `import` statements in
each target's srcs and flagging any that resolve to a package outside the
declared closure would be cheap and catch nearly all of it.

### 2. No `binary` target type, and no `lirk run`

`lirk` exposes only `build` and `test`, and `type` accepts only `library` and
`test`. There's no way to declare an entry point, so the actual application —
the thing this repo exists to produce — is the one artifact lirk has no opinion
about. We run it with `python3 -m cli.render` and lirk never knows it exists.

Concretely, that means the entry point is unbuildable and untestable as a
target: our `main()` was defined but never called, so `python3 -m cli.render`
did nothing at all, and `lirk build //...` reported OK throughout. A `binary`
type with an `entry_point` field, plus `lirk run //cli:orrery`, would have
turned that into a caught error instead of a silent no-op.

### 3. `srcs` accepts non-Python files without comment

Adding `notes.txt` to `srcs` built cleanly. `data` is accepted as a key, so the
intended split exists — but nothing steers you toward it, and a stray non-`.py`
entry in `srcs` is exactly the kind of thing that works until whatever consumes
`srcs` assumes it can import them. Rejecting non-`.py` in `srcs`, or warning,
would make the distinction self-teaching.

### 4. A missing `.lirk-root` fails confusingly from a subdirectory

Documented behaviour is "nearest ancestor of cwd containing a `.lirk-root`
marker file, else cwd itself". The fallback is the problem. With the marker
deleted:

- from the repo root: everything builds fine, because cwd happens to be right;
- from `cli/`: `lirk: //:cli: dependency '//orrery:orrery' does not exist`

The second message points at the dependency, but the actual fault is that the
root silently became `cli/`, so `//` now means something different than it did a
directory ago. You go looking at the wrong BUILD file. Two things would fix it:
say which directory was chosen as the root and why when falling back to cwd, and
note the root in the error when a `//` label fails to resolve.

This one bit the earlier attempt at this project, which is why `.lirk-root` is
now the first thing the README tells you to create.

### 5. Smaller things

- No `lirk fmt`, `lirk query`, or way to list targets. `grep -r '^name' */BUILD.lirk`
  is the current answer for "what exists here".
- Test output goes through unmodified, which is right, but a failing target
  prints the whole unittest dump followed by `lirk: 0/1 tests passed`. With a
  few packages the summary scrolls off. A trailing list of failed targets would
  help.
- `lirk --version` isn't a flag (it errors with the subcommand usage);
  `pip show lirk` is the workaround.

## Summary

For a 0.1.0 the core is sound: the label syntax, the caching, and the error
messages for malformed BUILD files are all what you'd want, and the
library/test split genuinely shaped this codebase for the better. The gap is
that it validates *declarations* thoroughly and *reality* not at all — an
undeclared import and an unbuildable entry point both sail through. Import
checking (#1) is the feature that would make it worth adopting over a plain test
runner.
