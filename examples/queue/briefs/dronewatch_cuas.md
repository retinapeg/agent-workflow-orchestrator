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

## 3. Look: the operator view in preview.html is the reference

The 3D replay must look like the same product as the operator view in `preview.html`
(`/preview?demo=viso`). Open it and copy its design, do not approximate it:

- the top bar: DroneWatch mark, the `SIMULATION · NOT LIVE` badge, the scenario select, the
  3 / 6 / 10 count buttons, the sensor-loss select, the Viso status chips;
- the left summary panel: group name, track count, HIGH / WATCH / LOW counts, TRACK LOST,
  camera assignment, RADAR and VISO-EO status lines;
- the right CONTACTS list: one row per track with id, state tag (COASTING, LOST and its
  seconds), range, band and motion word, lost rows highlighted as preview.html does;
- the map symbology, carried into 3D: the chevron aircraft symbols, R95 ellipses with their
  labels, `LAST KNOWN` and `PREDICTED` tags with times, the cued camera wedge from the
  Viso EO position (preview.html already draws it, so the replay must too), the dashed
  monitored-area ring with its radius label, SITE ALPHA, the scale bar and north arrow;
- the bottom transport: Play, Pause, Reset, Speed, `T+65.0 / 90 s`, plus the scrubber.

Use preview.html's own CSS variables, fonts, sizes, borders and spacing. Use every field
preview.html shows (bands, states, motion words) from the same source it uses. Remove the
serif typeface and everything left from the earlier light-show design. It must read as a
professional operations display: restrained, dense, legible, no decoration.

## 3a. Views, vision modes and terrain

Add these as display options. None of them changes the data or what the tracker knows.

- **Views** (a segmented control, default Overview):
  - Overview: the operator's orbit view of the whole scene.
  - Top-down: straight down, matching preview.html's 2D map so the two can be compared.
  - Sensor: from the Viso EO camera position, looking along the current cue, with the
    camera's field of view as the frame.
  - Chase: following the selected contact from behind and above, along its estimated
    heading, updating in real time as the replay plays.
  - Onboard: from the selected contact, looking along its estimated heading toward the site.
  Switching view or contact must be smooth and must not pause playback.
- **Vision modes** (a second control): Day, Night (low light, green-tinted) and Thermal
  (white-hot greyscale where aircraft and the site read as warm). These are render styles
  only. Label the active one on screen as `SYNTHETIC RENDER`, and say in `docs/REPLAY.md`
  that no sensor physics is modelled.
- **Synthetic terrain**: a deterministic procedural heightfield (fixed seed, no downloaded
  data) with gentle relief, drawn as a shaded wireframe or contour mesh in the dashboard
  palette, flat inside the monitored area. It must sit below every aircraft altitude in
  every run, it is scenery only, and it must not occlude labels or symbols. Add a toggle,
  and label it `SYNTHETIC TERRAIN · NOT SURVEYED`.

Keep it fast: 60 frames per second on a laptop with ten contacts in every view and mode.

## 4. Tests

Extend `tests/replay.test.cjs` so it proves, for every exported run: scrubbing to a time
equals playing to it; the run's sensor-loss window matches its mode; the mode and scenario
lists equal those in preview.html and `SENSOR_LOSS_MODES`; and distance-to-boundary matches
a direct calculation from the exported estimate. Also test that every view's camera is a pure function of the run, time and selected contact; that the terrain is identical on every load and lies below the lowest aircraft altitude in every exported run; and that vision modes change no value returned by `REPLAY.stateAt`. Keep every existing test passing. Do not
change `dronewatch/` or existing tests.
