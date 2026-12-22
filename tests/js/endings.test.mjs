import assert from "node:assert/strict";
import { test } from "node:test";

import { stateLabel } from "../../src/agent_arena/stage/conversation.mjs";
import { createRun, feedAll } from "../../src/agent_arena/stage/graph.mjs";
import { limitToRaise, resultHTML, resumeLabel } from "../../src/agent_arena/stage/timeline.mjs";

const spec = { nodes: [{ id: "build", kind: "build" }, { id: "tests", kind: "check" }] };
const stop = {
  what: "2 tests still fail, and the last repair fixed none of them.",
  where: "It stopped at the tests step, on commit 1234abcd.",
  next: "Open a new plan to try again, or finish the rest yourself.",
};
const same = { same: true, say: "Nothing in this run has changed since it stopped. Resume would run tests again on the same commit 1234abcd." };
const ended = (end = {}, meta = {}) => feedAll(createRun("sample"), [
  { agent: "run", kind: "run_started", seq: 1, mode: "flow", spec, destination: { checkout: "1:2" }, ...meta },
  ...(end ? [{ agent: "run", kind: "run_finished", seq: 2, ok: false, state: "failed", reason: "tests: raw words", stop, ...end }] : []),
]);
const card = (run, summary = {}) => resultHTML(run, { state: "failed", resumable: true, resume: same, ...summary }, null, {}, false);

test("a failed run says what stopped it, where and what to do next, in that order", () => {
  const html = card(ended());
  const at = [stop.what, stop.where, stop.next, same.say].map((words) => html.indexOf(words));
  assert.ok(at.every((place, i) => place > (at[i - 1] ?? 0)), html);
  assert.doesNotMatch(html, /raw words|existing failures|original revision/);
  assert.match(html, /<strong>Failed<\/strong>/);
  assert.equal(stateLabel({ state: "failed", baseline_failure: "Tests still fail." }), "Failed");
});

test("Resume is the main action only when it would do something different", () => {
  assert.equal(resumeLabel(same), "Recheck");
  assert.equal(resumeLabel({ same: true, limit: "calls" }), "Raise the limit");
  assert.equal(resumeLabel({ same: false, say: "Resume goes on from the build step." }), "Resume");
});

test("every limit that is used up has to be raised, and the first that is too low is named", () => {
  const limits = { calls: 4, cycles: 2, usd: "5" };
  const both = { same: true, limit: "calls", least: 6, also: { cycles: 3 } };
  assert.deepEqual(limitToRaise(both, limits, {}), { key: "calls", least: 6 });
  assert.deepEqual(limitToRaise(both, limits, { calls: 5, cycles: 3 }), { key: "calls", least: 6 });
  assert.deepEqual(limitToRaise(both, limits, { calls: 6 }), { key: "cycles", least: 3 });
  assert.equal(limitToRaise(both, limits, { calls: 6, cycles: 3 }), null);
  // Without a known amount, any higher one will do.
  const usd = { same: true, limit: "usd" };
  assert.deepEqual(limitToRaise(usd, limits, { usd: "5" }), { key: "usd", least: 0 });
  assert.equal(limitToRaise(usd, limits, { usd: "5.01" }), null);
  for (const free of [null, { same: false, say: "Resume goes on." }]) assert.equal(limitToRaise(free, limits, {}), null);
});

test("a run that can never go on offers a new plan, whatever ended it", () => {
  const again = /is-main" data-do="plan-again"/;
  for (const state of ["stopped", "out of budget"]) {
    const run = ended({ state, stopped: true });
    assert.match(card(run, { state: "stopped", resumable: false, resume: undefined }), again);
    assert.doesNotMatch(card(run, { state: "stopped" }), again);
  }
  assert.match(card(ended(null), { state: "interrupted", resumable: false, stop, resume: undefined }), again);
  assert.doesNotMatch(card(ended(null), { state: "interrupted", stop }), again);
});

test("a new plan is offered when no more specific button fits", () => {
  const again = /data-do="plan-again" data-run="sample"[^>]*>Open a new plan/;
  assert.match(card(ended()), again);
  assert.match(card(ended(), { resumable: false }), again);
  // A higher limit lets this same run go on. An owner stop and a diagnostic have their own button.
  assert.doesNotMatch(card(ended(), { resume: { ...same, limit: "calls" } }), again);
  const owner = [{ file: "core.py", functions: ["value"] }];
  const kept = feedAll(createRun("sample"), [
    { agent: "run", kind: "run_started", seq: 1, mode: "flow", spec, destination: { checkout: "1:2" } },
    { agent: "run", kind: "note", seq: 2, what: "team_blocked", message: "Stopped before building.", owner },
    { agent: "run", kind: "run_finished", seq: 3, ok: false, state: "failed", reason: "Stopped before building.", stop },
  ]);
  assert.match(card(kept, { resumable: false }), /data-do="preview-owner"/);
  assert.doesNotMatch(card(kept, { resumable: false }), again);
  const checks = { nodes: [{ id: "tests", kind: "check", command: "pytest" }] };
  assert.doesNotMatch(card(ended({}, { spec: checks })), again);
  // Recovery keeps a team's split, but only from the commit that the run started on.
  const split = { task: "Finish it.", nodes: [{ id: "build", kind: "build", split: true, require_files: true, takes: 2 }] };
  const team = card(ended({}, { spec: split }));
  assert.match(team, again);
  assert.match(team, /is-main" data-do="preview-recovery"/);
  // Without a known checkout there is nowhere to open it.
  assert.doesNotMatch(card(ended({}, { destination: null })), again);
});

test("a run that was cut off, or that an older version recorded, is explained as well", () => {
  const cut = { what: "The worker ended without recording a result.", where: "It stopped at the build step.", next: "Resume to go on from there." };
  const html = resultHTML(ended(null), { state: "interrupted", resumable: true, stop: cut,
    resume: { same: false, say: "Resume goes on from the last checkpoint." } }, null, {}, false);
  for (const words of [...Object.values(cut), "Resume goes on from the last checkpoint."]) assert.ok(html.includes(words), words);
  const older = card(ended({ stop: undefined }), { stop, baseline_failure: "No files changed, so 2 tests still fail on main (1234abcd)." });
  assert.match(older, /No files changed, so 2 tests still fail on main[\s\S]*It stopped at the tests step[\s\S]*Open a new plan/);
});
