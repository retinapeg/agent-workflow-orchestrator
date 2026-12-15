/* The one sample story every concept plays, so the three are compared on interaction, not content.
   Everything here is invented: the project "almanac", its code, its people and its numbers.

   One piece of work that changes shape four times:
     new      a new window on the project, before anything is asked
     solo     everyday coding: a direct conversation with one agent, ending in a real change
     team     the next request is bigger, so the same work grows into a team of models
     night    the rest is left to run overnight as a team of teams (shown at 01:38, mid-run)
     morning  07:12 the next day: what is ready, what needs you, what gave up
*/
(function () {
  const AWO = (window.AWO = window.AWO || {});

  /* ---------------------------------------------------------------- who can work */
  // "name" is what a person says. "id" is how the story refers to them.
  AWO.agents = {
    opus:   { id: "opus",   name: "Claude Opus",   short: "Opus",   family: "Claude", note: "Thinks longest. Plans, leads and reviews." },
    sonnet: { id: "sonnet", name: "Claude Sonnet", short: "Sonnet", family: "Claude", note: "The everyday partner. Builds and explains." },
    haiku:  { id: "haiku",  name: "Claude Haiku",  short: "Haiku",  family: "Claude", note: "Quick and light. Tests and small jobs." },
    astra:  { id: "astra",  name: "Codex Astra",   short: "Astra",  family: "Codex",  note: "Builds. Reviews Claude's work." },
    sol:    { id: "sol",    name: "Codex Sol",     short: "Sol",    family: "Codex",  note: "Builds. Good at long mechanical changes." },
  };
  // Reasoning effort has three settings in the engine. Each concept may word them its own way.
  AWO.efforts = [
    { id: "low", name: "Light", note: "Fast. For small, clear jobs." },
    { id: "medium", name: "Balanced", note: "The default." },
    { id: "high", name: "Deep", note: "Slower and more careful. For plans and hard bugs." },
  ];

  /* ---------------------------------------------------------------- the project */
  const project = {
    name: "almanac",
    path: "~/Code/almanac",
    branch: "main",
    about: "Imports weather-station readings, cleans them and syncs them to a shared archive.",
    language: "Python",
    tests: 128,
    packages: ["ingest", "store", "units", "qc", "sync", "export", "api", "auth", "cli", "config", "schedule", "stations", "alerts", "plots"],
    // What the app can truthfully know about a project before anything is asked (scene "new").
    pulse: [
      { kind: "state", title: "main is clean", detail: "Last commit yesterday at 18:20: “Add sample file for station 0417”." },
      { kind: "tests", title: "128 tests pass", detail: "Last run this morning at 09:58. They take 6 seconds." },
      { kind: "todo", title: "A note you left in the code", detail: "sync/uploader.py, line 88: “TODO: resume instead of starting again”.", start: "Make uploads resume instead of starting again." },
      { kind: "slow", title: "The last import was slow", detail: "almanac import samples/station-0417.csv took 41 seconds yesterday.", start: "almanac import takes 41 seconds on a 200 MB station file. Why is it so slow?" },
    ],
    earlier: [
      { title: "Units for the wind-gust columns", when: "Friday", with: ["sonnet"], last: "Kept: 2 files changed." },
      { title: "Why is qc dropping night readings?", when: "Thursday", with: ["sonnet", "astra"], last: "It was the timezone of station 0388." },
      { title: "Tidy the export formats", when: "Last week", with: ["opus", "astra", "sol"], last: "Ran overnight. 6 of 6 kept." },
    ],
  };

  /* ---------------------------------------------------------------- changes shown as real code */
  // t: " " unchanged, "+" added, "-" removed. Counts below match the lines exactly.
  const L = (t, text) => ({ t, text });
  const diffs = {
    writer: {
      file: "almanac/store/writer.py", added: 14, removed: 8,
      hunks: [{ at: "@@ -1,19 +1,25 @@", lines: [
        L(" ", '"""Write cleaned readings to the local store."""'),
        L(" ", ""),
        L(" ", "import sqlite3"),
        L("+", "from itertools import batched"),
        L(" ", ""),
        L(" ", 'INSERT_READING = """'),
        L(" ", "    INSERT INTO readings (station_id, taken_at, quantity, value, unit)"),
        L(" ", "    VALUES (?, ?, ?, ?, ?)"),
        L(" ", '"""'),
        L("+", "BATCH_SIZE = 5_000"),
        L(" ", ""),
        L(" ", ""),
        L("-", "def write_rows(conn: sqlite3.Connection, rows) -> int:"),
        L("-", '    """Insert rows one at a time. Returns how many were written."""'),
        L("-", "    written = 0"),
        L("-", "    for row in rows:"),
        L("-", "        conn.execute(INSERT_READING, row)"),
        L("-", "        conn.commit()"),
        L("-", "        written += 1"),
        L("-", "    return written"),
        L("+", "def write_rows(conn: sqlite3.Connection, rows) -> int:"),
        L("+", '    """Insert rows in batches, one transaction per batch.'),
        L("+", ""),
        L("+", "    A batch either lands whole or not at all, so a crash never leaves"),
        L("+", "    half a batch behind. Returns how many rows were written."),
        L("+", '    """'),
        L("+", "    written = 0"),
        L("+", "    for batch in batched(rows, BATCH_SIZE):"),
        L("+", "        with conn:  # commits on success, rolls back on error"),
        L("+", "            conn.executemany(INSERT_READING, batch)"),
        L("+", "        written += len(batch)"),
        L("+", "    return written"),
      ] }],
    },
    writerTest: {
      file: "tests/store/test_writer.py", added: 10, removed: 0,
      hunks: [{ at: "@@ -41,3 +41,13 @@ class WriterTests(unittest.TestCase):", lines: [
        L(" ", "        self.assertEqual(count_readings(self.conn), 3)"),
        L(" ", ""),
        L("+", "    def test_failed_batch_leaves_nothing_behind(self):"),
        L("+", "        rows = [good_row(i) for i in range(12_000)]"),
        L("+", "        rows[7_500] = bad_row()  # value is NULL, so the insert must fail"),
        L("+", ""),
        L("+", "        with self.assertRaises(sqlite3.IntegrityError):"),
        L("+", "            write_rows(self.conn, rows)"),
        L("+", ""),
        L("+", "        # the first batch landed whole; the broken one left nothing"),
        L("+", "        self.assertEqual(count_readings(self.conn), 5_000)"),
        L("+", ""),
      ] }],
    },
    safeFlag: {
      file: "almanac/cli/import_cmd.py", added: 6, removed: 1,
      hunks: [
        { at: "@@ -12,6 +12,11 @@ def add_arguments(parser):", lines: [
          L(" ", '    parser.add_argument("path", type=Path, help="station file to import")'),
          L("+", "    parser.add_argument("),
          L("+", '        "--safe",'),
          L("+", '        action="store_true",'),
          L("+", '        help="commit every row; slower, for disks that drop writes",'),
          L("+", "    )"),
          L(" ", ""),
        ] },
        { at: "@@ -31,7 +36,7 @@ def run(args):", lines: [
          L(" ", "    rows = read_station_file(args.path)"),
          L("-", "    written = write_rows(conn, rows)"),
          L("+", "    written = write_rows(conn, rows, safe=args.safe)"),
          L(" ", '    print(f"{written:,} readings imported")'),
        ] },
      ],
    },
    uploader: {  // the winning take of the team scene, the heart of it
      file: "almanac/sync/uploader.py", added: 19, removed: 6,
      hunks: [{ at: "@@ -80,12 +80,25 @@", lines: [
        L("-", "def upload(path: Path, archive_id: str, client: ArchiveClient) -> None:"),
        L("-", '    """Send the whole file."""'),
        L("-", "    # TODO: resume instead of starting again"),
        L("-", '    with path.open("rb") as file:'),
        L("-", "        client.put(archive_id, data=file)"),
        L("-", "    client.finish(archive_id)"),
        L("+", "CHUNK = 8 * 1024 * 1024  # 8 MB"),
        L("+", ""),
        L("+", ""),
        L("+", "def upload(path: Path, archive_id: str, client: ArchiveClient) -> None:"),
        L("+", '    """Send a file in chunks, carrying on from what the server already has."""'),
        L("+", "    progress = Progress.load(archive_id)"),
        L("+", "    have = client.bytes_received(archive_id)  # HEAD with a Range header"),
        L("+", "    progress.forget_after(have)"),
        L("+", ""),
        L("+", '    with path.open("rb") as file:'),
        L("+", "        file.seek(have)"),
        L("+", "        while chunk := file.read(CHUNK):"),
        L("+", "            client.put_range(archive_id, start=have, data=chunk)"),
        L("+", "            have += len(chunk)"),
        L("+", "            progress.confirm(have)  # on disk before we move on"),
        L("+", ""),
        L("+", "    client.finish(archive_id, sha256=file_digest(path))"),
        L("+", "    progress.clear()"),
        L(" ", ""),
      ] }],
    },
    progressFix: {  // what the reviewer sent back, and the fix in round 2
      file: "almanac/sync/progress.py", added: 4, removed: 1,
      hunks: [{ at: "@@ -22,5 +22,8 @@ class Progress:", lines: [
        L(" ", "    def confirm(self, offset: int) -> None:"),
        L(" ", "        self.offset = offset"),
        L("-", '        self._file.write_text(json.dumps({"offset": offset}))'),
        L("+", '        with self._file.open("w") as out:'),
        L("+", '            json.dump({"offset": offset}, out)'),
        L("+", "            out.flush()"),
        L("+", "            os.fsync(out.fileno())  # survive a crash right after a chunk"),
      ] }],
    },
    astraDependency: {  // take A before it was steered
      file: "almanac/sync/uploader.py", added: 3, removed: 0,
      hunks: [{ at: "@@ -1,6 +1,9 @@", lines: [
        L(" ", "from pathlib import Path"),
        L(" ", ""),
        L("+", "from requests_toolbelt import StreamingIterator"),
        L("+", "from requests_toolbelt.multipart import encoder"),
        L("+", ""),
        L(" ", "from almanac.sync.client import ArchiveClient"),
      ] }],
    },
    pyproject: {  // the one change the night run may not make without asking
      file: "pyproject.toml", added: 6, removed: 0, protected: true,
      hunks: [{ at: "@@ -38,3 +38,9 @@", lines: [
        L(" ", '[tool.coverage.run]'),
        L(" ", 'source = ["almanac"]'),
        L(" ", ""),
        L("+", "[tool.pytest.ini_options]"),
        L("+", 'testpaths = ["tests"]'),
        L("+", 'addopts = "-q --strict-markers"'),
        L("+", "markers = ["),
        L("+", '    "slow: needs the sample station files",'),
        L("+", "]"),
      ] }],
    },
    unitsOrder: {  // why one package gave up
      file: "tests/units/test_tables.py", added: 0, removed: 0,
      hunks: [{ at: "@@ class TableTests(unittest.TestCase):", lines: [
        L(" ", "    def test_load_tables(self):"),
        L(" ", "        tables.load()  # fills a module-level cache as a side effect"),
        L(" ", "        self.assertEqual(len(tables.CACHE), 41)"),
        L(" ", ""),
        L(" ", "    def test_gust_conversion(self):"),
        L(" ", "        # passes only if test_load_tables ran first"),
        L(" ", '        self.assertAlmostEqual(convert(10, "kn", "m/s"), 5.144, places=3)'),
      ] }],
    },
  };

  /* ---------------------------------------------------------------- scene: solo */
  const solo = {
    title: "Import speed",
    with: ["sonnet"], effort: "medium",
    turns: [
      { who: "you", at: "10:42", text: "almanac import takes 41 seconds on a 200 MB station file. Why is it so slow?" },
      { who: "sonnet", at: "10:44", took: "1 min 52 s",
        steps: [
          { did: "Read", what: "almanac/ingest/reader.py" },
          { did: "Read", what: "almanac/store/writer.py" },
          { did: "Ran", what: "python -m cProfile -m almanac import samples/station-0417.csv", result: "41.2 s in total, 39.6 s of it inside commit()" },
          { did: "Edited", what: "almanac/store/writer.py" },
          { did: "Edited", what: "tests/store/test_writer.py" },
          { did: "Ran", what: "python -m unittest", result: "129 tests pass" },
        ],
        finding: { label: "Where the 41.2 seconds went", parts: [
          { name: "commit(), once per row", seconds: 39.6 }, { name: "reading the file", seconds: 1.1 }, { name: "everything else", seconds: 0.5 } ] },
        text: "The reader is fine. The time goes in the writer: write_rows commits after every row, and this file has 1.9 million rows, so the disk is asked to sync 1.9 million times.\n\nI changed it to insert 5,000 rows per transaction. A batch either lands whole or not at all, and I added a test for exactly that.",
        diffs: ["writer", "writerTest"],
        checks: [ { name: "Tests", result: "129 pass", ok: true, detail: "python -m unittest, 6.4 s" }, { name: "Same import", result: "41.2 s → 3.4 s", ok: true, detail: "12 times faster on station-0417.csv" } ] },
      { who: "you", at: "10:47", text: "Keep the row-by-row path behind a --safe flag. Some of the field laptops have disks that drop writes." },
      { who: "sonnet", at: "10:48", took: "48 s",
        steps: [ { did: "Edited", what: "almanac/cli/import_cmd.py" }, { did: "Edited", what: "almanac/store/writer.py" }, { did: "Ran", what: "python -m unittest", result: "130 tests pass" } ],
        text: "Done. almanac import --safe commits each row as before. Without the flag it uses batches. One more test covers the flag.",
        diffs: ["safeFlag"],
        checks: [ { name: "Tests", result: "130 pass", ok: true, detail: "python -m unittest, 6.4 s" } ] },
    ],
    change: { branch: "import-speed", files: 4, added: 37, removed: 10, state: "Not kept yet. Your files are untouched until you keep it." },
    // The request that outgrows one agent, and the agent saying so. This is the way into "team".
    next: {
      you: { who: "you", at: "10:52", text: "Good. Now the bigger problem: an upload that loses its connection starts again from zero. Make uploads resumable." },
      offer: { who: "sonnet", at: "10:52", text: "That one reaches the sync client, the progress file and the retry rules, and there is more than one sensible way to do it. I would bring in a team: one model plans, three try it separately, the tests pick, and a model from the other family reviews the winner.", accept: "Bring in a team", decline: "Just you and me" },
    },
  };

  /* ---------------------------------------------------------------- scene: team */
  const team = {
    title: "Resumable uploads",
    request: solo.next.you.text,
    // The workflow as a sentence a person could read aloud. Each part can be changed.
    recipe: [
      { step: "plan",   label: "Plan",   who: ["opus"], effort: "high", says: "Opus plans" },
      { step: "build",  label: "Build",  pattern: "race", says: "three try it separately", takes: ["a", "b", "c"] },
      { step: "tests",  label: "Tests",  says: "the tests pick", command: "python -m unittest tests.sync", count: 47 },
      { step: "review", label: "Review", pattern: "other-family", says: "the other family reviews" },
      { step: "rounds", label: "Rounds", says: "up to 3 rounds each", limit: 3 },
    ],
    plan: { by: "opus", effort: "high", took: "48 s", points: [
      "The archive already accepts PUT with Content-Range, so nothing changes on the server.",
      "Send the file in 8 MB chunks. After each one the server confirms, record the offset in .almanac/uploads/<id>.json.",
      "On start, ask the server how many bytes it has and carry on from there, not from the progress file alone.",
      "Finish with a SHA-256 of the whole file. If it does not match, re-send only the chunks that differ.",
      "Tests to add: connection dropped mid-chunk, restart after a crash, checksum mismatch.",
    ] },
    takes: {
      a: { id: "a", name: "Take A", by: ["astra"], effort: "medium", reviewer: "opus",
        rounds: [
          { n: 1, built: "4 min 10 s", tests: { passed: 44, of: 47, failing: [
              { name: "test_resume_after_partial_chunk", why: "re-sent 8,388,608 bytes, expected 3,145,728" },
              { name: "test_checksum_mismatch_resends_only_bad_chunk", why: "re-sent the whole file" },
              { name: "test_progress_file_survives_restart", why: "FileNotFoundError: .almanac/uploads/a41c.json" } ] },
            diff: "astraDependency" },
          { n: 2, built: "3 min 05 s", tests: { passed: 47, of: 47 }, review: { by: "opus", approved: true, says: "Correct and well tested. It is 75 lines longer than it needs to be: the retry loop repeats the client's own." } },
        ],
        now: { round: 2, doing: "Rewriting the chunk loop with http.client", file: "almanac/sync/uploader.py" },
        result: { state: "passed", round: 2, files: 6, added: 287, removed: 40 } },
      b: { id: "b", name: "Take B", by: ["sonnet", "haiku"], effort: "medium", reviewer: "astra",
        // A pattern inside a pattern: this take is itself a pair.
        nested: { pattern: "pair", says: "Sonnet builds, Haiku writes the tests", roles: { sonnet: "builds", haiku: "writes the tests" } },
        rounds: [
          { n: 1, built: "3 min 40 s", tests: { passed: 47, of: 47 },
            review: { by: "astra", approved: false, at: "almanac/sync/progress.py", line: 24,
              says: "confirm() writes the progress file but never flushes it. A crash straight after a chunk is accepted loses that record, and the next start re-sends 8 MB. Flush and fsync before returning." } },
          { n: 2, built: "1 min 15 s", tests: { passed: 47, of: 47 }, diff: "progressFix", review: { by: "astra", approved: true, says: "Fixed. The progress file is on disk before the next chunk starts." } },
        ],
        now: { round: 2, doing: "Waiting for Astra's second review", file: "almanac/sync/progress.py" },
        result: { state: "chosen", round: 2, files: 5, added: 212, removed: 31, diff: "uploader" } },
      c: { id: "c", name: "Take C", by: ["sol"], effort: "medium", reviewer: "opus",
        rounds: [
          { n: 1, built: "5 min 20 s", tests: { passed: 39, of: 47 } },
          { n: 2, built: "4 min 02 s", tests: { passed: 41, of: 47 } },
          { n: 3, built: "4 min 31 s", tests: { passed: 43, of: 47 } },
        ],
        now: { round: 2, doing: "Chasing an off-by-one in the last chunk", file: "almanac/sync/chunks.py" },
        result: { state: "stopped", round: 3, why: "Used its 3 rounds. 43 of 47 tests pass." } },
    },
    // The scene opens here, mid-work.
    clock: { opensAt: "11:01", elapsed: "8 min", calls: 11 },
    // The four controls, each shown in use. A concept decides how they look and feel.
    controls: {
      steer: {  // step in on one agent while it works
        to: "astra", text: "Don't add a dependency. Use http.client and Range headers from the standard library.",
        receipt: "Astra will read this at its next step.", read: "Read at 11:02",
        reply: "Understood. I am removing requests-toolbelt and using http.client.",
        effect: { take: "a", doing: "Rewriting the chunk loop with http.client" } },
      effort: { who: "astra", from: "medium", to: "high", note: "Applies from its next round." },
      reassign: { step: "review", take: "b", from: "astra", to: "opus", note: "Opus reviews Take B from the next round." },
      addTask: { text: "Write the upgrade note for people who run their own archive.", to: "haiku", note: "Haiku starts when a take is chosen." },
      nest: { take: "b", pattern: "pair", says: "Take B is itself a pair: Sonnet builds, Haiku writes the tests." },
      stopOne: { take: "c", says: "Stop Take C" },
    },
    outcome: { at: "11:07", took: "14 min", calls: 19, chosen: "b",
      says: "Take B is chosen. It passed all 47 tests, the review found one real fault and it was fixed, and it is the smaller change.",
      branch: "resumable-uploads", files: 5, added: 212, removed: 31,
      alternatives: "Take A also passed, with 75 more lines. Take C was stopped after 3 rounds." },
    next: {
      you: { who: "you", at: "11:09", text: "Keep Take B. Tonight, move the whole test suite from unittest to pytest, all 14 packages, and get coverage to 85%. Ask me before touching CI or pyproject." },
      offer: { who: "opus", at: "11:10", text: "That is 14 separate jobs with the same shape, so I would run it as teams. I split the packages between four small teams. Each package is converted, must pass its own tests and reach 85% coverage, and is reviewed by the other family. I stop at 07:00 or after 600 model calls, whichever comes first, and anything touching CI or pyproject waits for you.", accept: "Start at 23:00", alt: "Start now" },
    },
  };

  /* ---------------------------------------------------------------- scenes: night and morning */
  // One list of the 14 packages, with where each stood at 01:38 and how it ended.
  const P = (name, team, by, night, end) => ({ name, team, by, night, end });
  const packages = [
    P("ingest",   1, "haiku", { state: "ready", at: "23:41", round: 1 },   { state: "ready", round: 1, tests: 31, cover: [84, 91], added: 188, removed: 240 }),
    P("store",    1, "haiku", { state: "ready", at: "00:12", round: 1 },   { state: "ready", round: 1, tests: 23, cover: [88, 93], added: 120, removed: 171 }),
    P("units",    1, "sol",   { state: "working", round: 3, doing: "Third try: two tests still depend on running order" }, { state: "gave-up", round: 3, at: "03:30" }),
    P("qc",       1, "haiku", { state: "working", round: 2, doing: "Coverage is 79%. Writing tests for the night-reading filter" }, { state: "ready", round: 2, at: "02:20", tests: 38, cover: [71, 86], added: 264, removed: 150 }),
    P("sync",     2, "sol",   { state: "ready", at: "00:48", round: 2 },   { state: "ready", round: 2, tests: 47, cover: [80, 88], added: 301, removed: 322 }),
    P("export",   2, "haiku", { state: "ready", at: "00:31", round: 1 },   { state: "ready", round: 1, tests: 19, cover: [76, 87], added: 140, removed: 128 }),
    P("api",      2, "sol",   { state: "working", round: 1, doing: "Converting 26 tests in tests/api" }, { state: "ready", round: 1, at: "01:52", tests: 26, cover: [83, 89], added: 175, removed: 201 }),
    P("auth",     2, "haiku", { state: "waiting", round: 0 },               { state: "ready", round: 2, at: "03:58", tests: 17, cover: [69, 85], added: 132, removed: 96 }),
    P("cli",      3, "haiku", { state: "needs-you", since: "01:12", round: 1, doing: "Wants to add 6 lines to pyproject.toml" }, { state: "needs-you", since: "01:12", round: 1, tests: 29, cover: [78, 86], added: 160, removed: 187 }),
    P("config",   3, "haiku", { state: "ready", at: "23:58", round: 1 },   { state: "ready", round: 1, tests: 12, cover: [90, 94], added: 61, removed: 88 }),
    P("schedule", 3, "haiku", { state: "waiting", round: 0 },               { state: "ready", round: 1, at: "02:47", tests: 21, cover: [82, 88], added: 118, removed: 140 }),
    P("stations", 4, "sol",   { state: "ready", at: "01:20", round: 1 },   { state: "ready", round: 1, tests: 24, cover: [85, 90], added: 133, removed: 159 }),
    P("alerts",   4, "haiku", { state: "working", round: 1, doing: "Converting setUp and tearDown into fixtures" }, { state: "ready", round: 3, at: "05:12", tests: 22, cover: [74, 86], added: 197, removed: 143 }),
    P("plots",    4, "sol",   { state: "waiting", round: 0 },               { state: "ready", round: 1, at: "04:41", tests: 15, cover: [61, 85], added: 210, removed: 77 }),
  ];
  const teams = [
    { id: 1, name: "Data in",      lead: "sonnet", workers: ["haiku", "haiku", "sol"],  packages: ["ingest", "store", "units", "qc"] },
    { id: 2, name: "Data out",     lead: "astra",  workers: ["sol", "sol", "haiku"],    packages: ["sync", "export", "api", "auth"] },
    { id: 3, name: "Command line", lead: "sonnet", workers: ["haiku", "haiku"],         packages: ["cli", "config", "schedule"] },
    { id: 4, name: "Extras",       lead: "astra",  workers: ["sol", "haiku"],           packages: ["stations", "alerts", "plots"] },
  ];
  const night = {
    title: "Tests to pytest",
    request: team.next.you.text,
    lead: { who: "opus", effort: "high" },
    // A pattern inside a pattern inside a pattern, readable as a sentence.
    shape: "Opus leads four teams. Each team lead hands out packages. Each package is converted, tested, measured and reviewed, up to 3 rounds.",
    perPackage: [ { step: "convert", label: "Convert" }, { step: "tests", label: "Its tests pass" }, { step: "cover", label: "Coverage 85% or more" }, { step: "review", label: "Reviewed by the other family" } ],
    limits: { until: "07:00", calls: 600, rounds: 3, ask: [".github/", "pyproject.toml"] },
    teams, packages,
    now: { time: "01:38", started: "23:00", calls: 212, ready: 6, working: 4, needsYou: 1, waiting: 3, cover: [81.2, 83.9] },
    needsYou: { package: "cli", since: "01:12", from: "sonnet", text: "The cli tests need a pytest marker for the slow sample files. Registering it means 6 new lines in pyproject.toml, which you asked me not to touch without you. The cli branch is ready apart from that. The rest of the team has moved on.", diff: "pyproject", approve: "Allow these 6 lines", refuse: "No, find another way" },
    log: [
      { at: "23:00", who: "opus", text: "Split 14 packages between 4 teams." },
      { at: "23:41", who: "haiku", text: "ingest is ready. 31 tests, coverage 84% to 91%.", package: "ingest" },
      { at: "23:58", who: "haiku", text: "config is ready.", package: "config" },
      { at: "00:12", who: "haiku", text: "store is ready.", package: "store" },
      { at: "00:31", who: "haiku", text: "export is ready.", package: "export" },
      { at: "00:48", who: "sol", text: "sync is ready after 2 rounds. Sonnet sent it back once: a fixture left a temporary folder behind.", package: "sync" },
      { at: "01:12", who: "sonnet", text: "cli needs you: it wants to add 6 lines to pyproject.toml.", package: "cli", needsYou: true },
      { at: "01:20", who: "sol", text: "stations is ready.", package: "stations" },
    ],
    // What can be done to a run like this while it works.
    controls: {
      noteToLead: { text: "If plots gets expensive, skip it and tell me why.", receipt: "Opus will read this at its next step.", reply: "Noted. I will give plots one round and stop there if it is not close." },
      pauseTeam: { team: 4, says: "Pause Extras" },
      raiseLimit: { from: 600, to: 800, says: "Allow up to 800 model calls" },
      stopAll: { says: "Stop everything", note: "Finished packages stay ready. Nothing is merged." },
    },
  };
  const morning = {
    title: "Tests to pytest",
    time: "07:12", finished: "05:12", took: "6 h 12 min", calls: 418, callLimit: 600,
    headline: "12 of 14 packages are ready. 1 needs you. 1 gave up.",
    cover: [81.2, 86.4],
    says: "Nothing is merged. The 12 ready changes are on their own branches, pytest/ingest to pytest/plots, each passing its tests at 85% coverage or more and reviewed by the other family.",
    by: "opus",
    packages, teams,
    laterLog: [
      { at: "01:52", who: "sol", text: "api is ready.", package: "api" },
      { at: "02:20", who: "haiku", text: "qc is ready after 2 rounds. 9 new tests took coverage from 71% to 86%.", package: "qc" },
      { at: "02:47", who: "haiku", text: "schedule is ready.", package: "schedule" },
      { at: "03:30", who: "sonnet", text: "units gave up after 3 rounds.", package: "units", gaveUp: true },
      { at: "03:58", who: "haiku", text: "auth is ready after 2 rounds.", package: "auth" },
      { at: "04:41", who: "sol", text: "plots is ready.", package: "plots" },
      { at: "05:12", who: "haiku", text: "alerts is ready after 3 rounds. A test that depended on the clock now freezes it.", package: "alerts" },
      { at: "05:12", who: "opus", text: "Wrote the summary and stopped. 418 of 600 model calls used." },
    ],
    needsYou: night.needsYou,
    gaveUp: { package: "units", by: "sol", lead: "sonnet", rounds: 3, diff: "unitsOrder",
      text: "Two tests in units only pass when test_load_tables has run first, because it fills a cache as a side effect. unittest ran them in that order by accident. pytest does not promise to. The honest fix is in almanac/units/tables.py, which is not test code, so I stopped instead of loosening the tests.",
      actions: { takeOver: "Work on it with Sonnet", sendBack: "Send it back with a note", leave: "Leave it for now" } },
    keepAll: "Keep all 12", reviewOne: "Review one by one",
    // The way back to a direct conversation: the loop closes where it began.
    next: { opens: "solo", with: "sonnet", title: "units: tests that depend on order", text: "Let's fix the cache in almanac/units/tables.py so the units tests stop depending on order." },
  };

  AWO.story = { project, diffs, scenes: { solo, team, night, morning } };
  AWO.sceneOrder = [
    { id: "new", label: "New window", about: "Before anything is asked" },
    { id: "solo", label: "Everyday coding", about: "A direct conversation with one agent" },
    { id: "team", label: "A team", about: "The same work grows into several models" },
    { id: "night", label: "Overnight", about: "A team of teams, at 01:38" },
    { id: "morning", label: "Next morning", about: "07:12: what is ready and what needs you" },
  ];
})();
