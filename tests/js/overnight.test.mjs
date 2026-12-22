import assert from "node:assert/strict";
import { test } from "node:test";
import { duration, limitSummary, proposalHTML } from "../../src/agent_arena/stage/conversation.mjs";
import { resultHTML } from "../../src/agent_arena/stage/timeline.mjs";
import { commitPendingLimits, flowProposal } from "../../src/agent_arena/stage/composer.mjs";

const night = () => ({
  overnight: true,
  task: "Get this project working overnight.",
  repo: "/demo",
  nodes: [
    { id: "plan", kind: "plan", model: "codex:gpt-6.3-astra" },
    { id: "build", kind: "build", model: "codex:gpt-6.3-astra", other_tool: "claude:sonnet" },
    { id: "tests", kind: "check", command: "python3 -m unittest" },
    { id: "review", kind: "review", model: "claude:sonnet", independent: true },
    { id: "deliver", kind: "deliver" },
    { id: "recover", kind: "plan", model: "codex:gpt-6.3-astra", recovery: true },
    { id: "repair", kind: "build", model: "codex:gpt-6.3-astra", other_tool: "claude:sonnet" },
  ],
  edges: [
    { from: "plan", to: "build", when: "always" },
    { from: "build", to: "tests", when: "always" },
    { from: "tests", to: "review", when: "pass" },
    { from: "tests", to: "recover", when: "fail" },
    { from: "review", to: "deliver", when: "approved" },
    { from: "review", to: "recover", when: "refused" },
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
  assert.match(html, /Repairs go on while they make progress\. If one makes no progress, Claude Sonnet gets one try\./);
  assert.match(html, /sets that failure aside and goes on with the rest\. A failing check never passes/);
  assert.match(html, /No fixed number of repairs/);
  assert.doesNotMatch(html, /one repair|Up to one recovery/);
});

test("an ordinary plan says nothing about the night", () => {
  const spec = night();
  delete spec.overnight;
  spec.edges[3].max = 3;
  spec.edges[5].max = 1;
  Object.assign(spec.limits, { minutes: 90, calls: 10, cycles: 3 });
  const html = page(spec);
  assert.doesNotMatch(html, /Overnight/);
  assert.match(html, /up to 3 repairs/);
  assert.match(html, /90 min · 10 calls/);
});

test("a number of repairs that he named is shown at night too", () => {
  const spec = night();
  spec.edges[3].max = 5;
  spec.edges[5].max = 1;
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
  assert.ok(!flow.spec.nodes.some((n) => n.other_tool), "one try at a time by day");
  commitPendingLimits(flow, pending(true), true);
  assert.deepEqual(flow.spec.edges.filter((e) => e.to === "recover").map((e) => e.max), [undefined, undefined]);
  const others = Object.fromEntries(flow.spec.nodes.map((n) => [n.id, n.other_tool]));
  assert.deepEqual([others.build, others.repair, others.review], ["claude:sonnet", "claude:sonnet", "codex:gpt-6.3-astra"]);
  assert.equal(others.recover, undefined, "no other model plans here");
});

test("with one tool the plan promises no second one", () => {
  const spec = night();
  for (const node of spec.nodes) delete node.other_tool;
  assert.match(page(spec), /If one makes no progress, the run sets that failure aside and goes on/);
});

test("in the morning the result says what works now and what is left", () => {
  const night = { "Works now": "3 of the 4 tests that failed at the start now pass.", Left: "tests/test_a.py::test_1 (Claude and Codex could not repair it).", Branch: "The work so far is on team/run at 1234abcd." };
  const run = { name: "run", mode: "flow", meta: { spec: { nodes: [{ kind: "build" }] } }, checks: [], steps: [], notes: [], agents: new Map(), end: { state: "failed", ok: false, gates: { tests: "fail" }, night, stop: { what: "1 test still fails.", where: "It stopped at the tests step.", next: "Repair what is left yourself." } } };
  const html = resultHTML(run, { state: "failed" }, null, {}, "", "");
  assert.match(html, /<strong>Works now<\/strong> · 3 of the 4 tests/);
  assert.match(html, /<strong>Left<\/strong> · tests\/test_a\.py::test_1 \(Claude and Codex could not repair it\)/);
});

test("a build from no branch cannot start, and the plan says why", () => {
  const spec = { ...night(), overnight: false };
  const models = ["codex:gpt-6.3-astra", "claude:sonnet"];
  const said = "No branch is checked out, so the result could not be accepted. Check out a branch first.";
  const proposal = flowProposal({ spec, shape: [], no_branch: said }, models);
  assert.equal(proposal.ready, false);
  assert.deepEqual(proposal.problems, [said]);
  assert.equal(flowProposal({ spec, shape: [] }, models).ready, true);
});
