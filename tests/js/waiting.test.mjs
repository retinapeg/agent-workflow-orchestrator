import assert from "node:assert/strict";
import { test } from "node:test";
import { stateLabel, waitLabel } from "../../src/agent_arena/stage/conversation.mjs";
import { feed, createRun } from "../../src/agent_arena/stage/graph.mjs";
import { timelineHTML } from "../../src/agent_arena/stage/timeline.mjs";

const until = "2026-12-01T03:00:00+00:00";
const clock = new Date(until).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
const time = "2026-12-01T01:00:00+00:00";
const waiting = { agent: "run", kind: "note", what: "waiting", until, time, seq: 2,
  message: "Codex's usage limit is reached. The work is saved. The next try is at 03:00." };

function started() {
  const spec = { task: "Fix it", nodes: [{ id: "build", kind: "build" }], edges: [], limits: {} };
  const run = createRun("run");
  feed(run, { agent: "run", kind: "run_started", mode: "flow", task: "Fix it", spec, seq: 1, time });
  return run;
}

test("a run that waits for a tool says until when", () => {
  const run = started();
  feed(run, waiting);
  assert.equal(waitLabel(run.waiting), `Waiting until ${clock}`);
  assert.equal(stateLabel({ state: "running", waiting: { until } }), `Waiting until ${clock}`);
  assert.equal(stateLabel({ state: "running", waiting: null }), "Working");
  const html = timelineHTML(run, [], true);
  assert.match(html, /<strong>Codex(?:'|&#39;|&#x27;)s usage limit is reached<\/strong>/);
  assert.match(html, /The next try is at 03:00\./);
});

test("the wait ends with the next try, or with the run", () => {
  for (const end of [
    { agent: "run", kind: "note", what: "waited", message: "The wait for Codex is over. The step goes on.", seq: 3, time },
    { agent: "run", kind: "run_finished", state: "stopped", ok: false, seq: 3, time },
    { agent: "run", kind: "run_resumed", seq: 3, time },
  ]) {
    const run = started();
    feed(run, waiting);
    feed(run, end);
    assert.equal(run.waiting, null, end.kind);
  }
});

const note = (what, more = {}) => ({ agent: "run", kind: "note", what, time, seq: 2, message: "", ...more });

test("each wait ends on its own, and the charger's comes first", () => {
  const run = started();
  const late = "2026-12-01T05:00:00+00:00";
  feed(run, note("waiting", { provider: "codex", until: late }));
  feed(run, note("waiting", { provider: "claude", until }));
  assert.equal(run.waiting.until, until, "the next try");
  feed(run, note("waited", { provider: "claude" }));
  assert.equal(run.waiting?.until, late, "Codex is still away");
  feed(run, note("waiting", { warning: "power" }));
  assert.equal(waitLabel(run.waiting), "Waiting for the charger", "the one that he can end");
  feed(run, note("waited", { provider: "codex" }));
  assert.equal(run.waiting?.for, "power");
  feed(run, note("waited"));
  assert.equal(run.waiting, null);
});

test("a run in which a step works is not shown as waiting", () => {
  const run = started();
  const step = (kind, step, more) => feed(run, { agent: "run", kind, step, lane: "b2", visit: 1, seq: 3, time, ...more });
  const agent = (kind, name, dispatch, more) => feed(run, { agent: name, kind, dispatch, seq: 3, time, ...more });
  feed(run, note("waiting", { provider: "codex", until }));
  step("step_started", "build", { type: "build", model: "claude:sonnet" });
  agent("agent_started", "b2.build-1", 2, { step: "build", lane: "b2", provider: "claude", model: "sonnet" });
  assert.equal(run.waiting, null, "Claude works");
  agent("agent_finished", "b2.build-1", 2, { step: "build", lane: "b2", ok: true, calls: [] });
  step("step_finished", "build", { outcome: "pass" });
  assert.equal(run.waiting?.until, until);
  step("step_started", "tests", { type: "check", model: "" });
  assert.equal(run.waiting, null, "the tests run without an agent");
  step("step_finished", "tests", { outcome: "pass" });
  assert.equal(run.waiting?.until, until);
  agent("agent_started", "b1.build-1.ready3", 3, { lane: "b1", provider: "codex", model: "gpt-5" });
  assert.equal(run.waiting?.until, until, "a small call only asks whether the wait is over");
  // A new process cannot finish what a lost one had begun.
  agent("agent_started", "b2.build-2", 4, { step: "build", lane: "b2", provider: "claude", model: "sonnet" });
  feed(run, { agent: "run", kind: "run_resumed", seq: 4, time });
  feed(run, note("waiting", { provider: "codex", until }));
  assert.equal(run.waiting?.until, until);
});
