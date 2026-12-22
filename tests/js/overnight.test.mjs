import assert from "node:assert/strict";
import { test } from "node:test";
import { duration, limitSummary, proposalHTML } from "../../src/agent_arena/stage/conversation.mjs";
import { commitPendingLimits } from "../../src/agent_arena/stage/composer.mjs";

const night = () => ({
  overnight: true,
  task: "Get this project working overnight.",
  repo: "/demo",
  nodes: [
    { id: "plan", kind: "plan", model: "codex:gpt-6.3-astra" },
    { id: "build", kind: "build", model: "codex:gpt-6.3-astra" },
    { id: "tests", kind: "check", command: "python3 -m unittest" },
    { id: "review", kind: "review", model: "claude:sonnet", independent: true },
    { id: "deliver", kind: "deliver" },
    { id: "recover", kind: "plan", model: "codex:gpt-6.3-astra", recovery: true },
    { id: "repair", kind: "build", model: "codex:gpt-6.3-astra" },
  ],
  edges: [
    { from: "plan", to: "build", when: "always" },
    { from: "build", to: "tests", when: "always" },
    { from: "tests", to: "review", when: "pass" },
    { from: "tests", to: "recover", when: "fail" },
    { from: "review", to: "deliver", when: "approved" },
    { from: "review", to: "recover", when: "refused", max: 1 },
    { from: "recover", to: "repair", when: "always" },
    { from: "repair", to: "tests", when: "always" },
  ],
  limits: { minutes: 480, calls: 240, parallel: 1, rounds: 1, cycles: 240, retries: 1 },
});
const page = (spec) => proposalHTML({ text: spec.task, repo: spec.repo, proposal: { request: { mode: "flow", spec } } }, null, { ready: true, input: "" });

test("the plan names the hours and calls of an overnight run before approval", () => {
  const html = page(night());
  assert.match(html, /Overnight run<\/strong> · up to 8 hours · up to 240 agent calls/);
  assert.ok(html.indexOf("Overnight run") < html.indexOf("Approve & run"), "before the button");
  assert.match(html, /more repairs while they make progress/);
  assert.match(html, /No fixed number of repairs/);
  assert.doesNotMatch(html, /one repair|Up to one recovery/);
});

test("an ordinary plan says nothing about the night", () => {
  const spec = night();
  delete spec.overnight;
  spec.edges[3].max = 3;
  Object.assign(spec.limits, { minutes: 90, calls: 10, cycles: 3 });
  const html = page(spec);
  assert.doesNotMatch(html, /Overnight/);
  assert.match(html, /up to 3 repairs/);
  assert.match(html, /90 min · 10 calls/);
});

test("a number of repairs that he named is shown at night too", () => {
  const spec = night();
  spec.edges[3].max = 5;
  spec.limits.cycles = 5;
  assert.match(page(spec), /up to 5 repairs/);
});

test("long limits are given in hours", () => {
  assert.deepEqual([15, 90, 120, 300, 450].map(duration), ["15 min", "90 min", "2 hours", "5 hours", "7 hours 30 min"]);
  assert.match(limitSummary({ minutes: 480, calls: 240, parallel: 1 }), /^8 hours · 240 calls/);
});

test("the overnight box opens and closes the number of repairs with it", () => {
  const flow = { spec: night(), history: [] };
  const pending = (overnight) => ({ values: { minutes: "90", calls: "10" }, context: "selective", protect: "", overnight, dirty: true });
  commitPendingLimits(flow, pending(false), true);
  assert.equal(flow.spec.overnight, false);
  assert.deepEqual(flow.spec.edges.filter((e) => e.to === "recover").map((e) => e.max), [3, 1]);
  commitPendingLimits(flow, pending(true), true);
  assert.deepEqual(flow.spec.edges.filter((e) => e.to === "recover").map((e) => e.max), [undefined, 1]);
});
