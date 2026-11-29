Build an interactive 3D browser replay of one prerecorded synthetic drone-show scene.

Read `docs/SYNTHETIC_CAMERA.md`, `scripts/render_viso_media.py` and `camera.html` first. The
repository already has a procedural 3D renderer that exports camera clips; reuse its scene and
drone motion rather than inventing new ones.

Deliver:

1. `replay.html`: one self-contained page, no network requests and no external libraries, that
   draws the scene on a canvas and has:
   - orbit (drag to rotate the view, wheel or pinch to zoom);
   - play and pause;
   - a time scrubber covering the whole scene, with the current time shown.
   The scene data is embedded in the page or in one JSON file beside it that a script in this
   repository generates deterministically.
2. The scene state must be a pure function of time. Put the logic in
   `<script id="replay-core">` exposing an object `REPLAY` with at least
   `REPLAY.duration` (seconds) and `REPLAY.stateAt(t)` returning every drone's position at
   time `t`, the same way `camera.html` exposes `CAMERA` to `tests/camera.test.cjs`.
3. `tests/replay.test.cjs`, run with `node --test`, proving at least:
   - scrubbing to a time gives the same state as playing to it: stepping the playback clock
     from 0 to `t` in small steps ends in exactly `REPLAY.stateAt(t)`, for several `t`;
   - `stateAt` is deterministic (two calls agree) and defined at 0 and at `duration`;
   - the scene has more than one drone and they actually move.
4. A short `docs/REPLAY.md`: how to open it, what is synthetic, and what is not tested (for
   example: no browser automation ran, if that is the case).
5. Link the replay from `README.md` in one line.

Hard rules:
- Everything is synthetic and must be labelled so on the page. Do not claim detection,
  tracking or real footage.
- Do not change existing tests or the `dronewatch/` package.
- Do not record a video and do not claim one exists.
