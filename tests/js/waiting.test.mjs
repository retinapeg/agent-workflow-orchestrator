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
