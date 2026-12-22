import assert from "node:assert/strict";
import { test } from "node:test";
import { batteryNote, proposalHTML, stateLabel } from "../../src/agent_arena/stage/conversation.mjs";
import { createRun, feed } from "../../src/agent_arena/stage/graph.mjs";

const spec = { task: "Fix it overnight", repo: "/p", overnight: true, limits: { minutes: 480, calls: 240 },
  nodes: [{ id: "build", kind: "build", model: "codex:gpt-5" }, { id: "tests", kind: "check", command: "pytest" }],
  edges: [{ from: "build", to: "tests" }, { from: "tests", to: "build", when: "fail" }] };

function shown(power, overnight = true) {
  const request = { mode: "flow", text: spec.task, repo: "/p", spec: { ...spec, overnight } };
  const draft = { text: spec.task, repo: "/p", turns: [], proposal: { ready: true, revision: "rev-1", request } };
  return proposalHTML(draft, { name: "p", path: "/p" }, { ready: true, busy: "", input: "", resolving: false, power });
}

test("on battery the plan says so, waits for the charger and offers to start anyway", () => {
  const html = shown({ plugged: false, percent: 60 });
  assert.match(html, /This Mac is on battery at 60%\. The run waits for the charger before it starts\./);
  assert.match(html, /starts it now and waits once the battery is at 20%\./);
  assert.match(html, /data-do="start-on-battery" data-revision="rev-1">Start on battery</);
  assert.match(html, /data-do="start" data-revision="rev-1">Approve (?:&|&amp;) wait for the charger</);
  assert.match(batteryNote(spec, { plugged: false, percent: 15 }), /starts it now\. Plug the Mac in soon\.$/);
  assert.match(batteryNote(spec, { plugged: false, percent: null }), /^This Mac is on battery\. /);
});

test("plugged in, unknown or by day the plan has one button", () => {
  for (const html of [shown({ plugged: true, percent: 60 }), shown(null), shown({ plugged: false, percent: 60 }, false)]) {
    assert.doesNotMatch(html, /battery|charger/);
    assert.match(html, /Approve (?:&|&amp;) run</);
  }
});

test("a run that waits for the charger says so until it goes on", () => {
  const run = createRun("run");
  const time = "2026-12-01T01:00:00+00:00";
  feed(run, { agent: "run", kind: "run_started", mode: "flow", task: spec.task, spec, seq: 1, time });
  feed(run, { agent: "run", kind: "note", what: "waiting", warning: "power", message: "This Mac is on battery.", seq: 2, time });
  assert.equal(stateLabel({ state: "running", waiting: run.waiting }), "Waiting for the charger");
  feed(run, { agent: "run", kind: "note", what: "waited", message: "The charger is in. The run goes on.", seq: 3, time });
  assert.equal(run.waiting, null);
});
