Turn `replay.html` into a counter-UAS operator replay that looks and behaves like the rest
of DroneWatch, and keeps every run option the live preview offers.

Read first: `preview.html`, `index.html`, `TACTICAL_UI.md`, `dronewatch/api/preview.py`
(`SENSOR_LOSS_MODES` and the track and path endpoints), `dronewatch/synthetic/`,
`dronewatch/tracks/`, `dronewatch/domain/`, `docs/REPLAY.md`, `scripts/export_replay.py` and
`tests/replay.test.cjs`.

## 1. Every run option, offline

`replay.html` shows one fixed run. `preview.html` lets the operator choose. The replay must
offer the same choices, with no server:

- every scenario in preview.html's scenario list;
- every entry in `SENSOR_LOSS_MODES` plus normal operation (radar off, all positional inputs
  off, bearing-only backup, EO position backup, the 30-second radar loss, and the 30-second
  loss with the Viso camera cued to lost contacts), using the same ids and labels;
- the same aircraft counts and seeds preview.html offers, as far as file size allows. If you
  must limit them, keep seed 42 and every count, and say so in `docs/REPLAY.md`.

Extend `scripts/export_replay.py` to generate one data file per combination by calling the
same code the preview API calls, deterministically. Load a run when it is chosen (files must
work when the page is opened from disk, so load them as scripts, not with fetch). Keep
`REPLAY.stateAt(t)` a pure function of the chosen run and time.

## 2. Counter-UAS content, from the code only

Show what an operator at a protected site needs, using values the repository already
computes. Look in `dronewatch/domain/` (threat, classification, groups, latency, track) and
`dronewatch/tracks/` (attention, cueing, uncertainty, site) and use what the preview pipeline
really produces for these runs:

- the protected site and its monitored radius, drawn to scale;
- per track: status, priority, time since last update, and whether its position is measured
  or predicted right now;
- distance to the monitored boundary and closing speed, computed from the tracker's estimate
  (not ground truth), with the formula stated in `docs/REPLAY.md`;
- the sensor-loss window on the timeline and, during it, a clear visual difference between
  measured and predicted tracks, with uncertainty growing;
- camera cues and reacquisitions as timeline events and in the track list;
- which track the attention logic ranks first at each moment, if the pipeline produces it;
- a comparison strip: tracking error against ground truth over time for the chosen run, so
  switching modes shows what each backup sensor buys.

Do not invent a threat score, a classification, a radar coverage volume, or any figure the
code does not produce. Do not add engagement, defeat or targeting features. Anything the
operator might expect that the code cannot supply goes in `docs/REPLAY.md` under "Not shown".
Everything is synthetic and must stay labelled SYNTHETIC.

## 3. Look

Match `index.html` exactly: its colour variables (`--bg`, `--panel`, `--line`, `--ink`,
`--muted`, `--mint`, `--amber`, `--red`), its fonts, panels, buttons, uppercase mono labels
and spacing. Remove the serif typeface and anything left from the earlier light-show design
(sky, mountains, stars, runway scenery, glow). Draw the 3D scene in the dashboard's radar
idiom: dark ground, thin grid, range rings. Link to and from `index.html` and `preview.html`.

## 4. Tests

Extend `tests/replay.test.cjs` so it proves, for every exported run: scrubbing to a time
equals playing to it; the run's sensor-loss window matches its mode; the mode and scenario
lists equal those in preview.html and `SENSOR_LOSS_MODES`; and distance-to-boundary matches
a direct calculation from the exported estimate. Keep every existing test passing. Do not
change `dronewatch/` or existing tests.
