import assert from "node:assert/strict";
import { test } from "node:test";
import { duration, limitSummary, proposalHTML } from "../../src/agent_arena/stage/conversation.mjs";
import { resultHTML } from "../../src/agent_arena/stage/timeline.mjs";
import {
  LIMITS, commitPendingLimits, countsRounds, flowProposal, formLimits, limitsHTML, switchCycles, undoHistory,
} from "../../src/agent_arena/stage/composer.mjs";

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

// What he does in the limits form: type something, tick or clear the box, type something more.
const edit = (flow, { overnight = Boolean(flow.spec.overnight), before = {}, after = {} } = {}) => {
  const shown = formLimits(flow.spec);
  const values = Object.fromEntries(Object.keys(LIMITS).map((key) => [key, String(shown[key] ?? "")]));
  const cycles = values.cycles;
  Object.assign(values, before);
  if (overnight !== Boolean(flow.spec.overnight)) values.cycles = switchCycles(flow, values.cycles, cycles, overnight);
  Object.assign(values, after);
  assert.ok(commitPendingLimits(flow, { values, context: "selective", protect: "", overnight, dirty: true }, true).ok);
  return [flow.spec.edges.filter((e) => ["fail", "refused"].includes(e.when)).map((e) => e.max), flow.spec.limits.cycles];
};
const day = (repairs = 3) => {
  const spec = night();
  delete spec.overnight;
  spec.edges[5].when = "fail"; // as the server writes it
  [spec.edges[3].max, spec.edges[5].max] = [repairs, 1];
  spec.limits = { minutes: 90, calls: 10, parallel: 1, rounds: 1, cycles: repairs, retries: 0 };
  return spec;
};
const open = [[undefined, undefined], undefined];
const longer = { before: { minutes: "480", calls: "240" } };

test("an overnight plan shows no loop cycles until he sets some, and no rounds that do nothing", () => {
  const field = (html, name) => html.match(new RegExp(`<label[^>]*>[^<]*<input[^>]*name="${name}"[^>]*>`))[0];
  const form = (spec, resume = false, bounds = {}) =>
    limitsHTML(formLimits(spec), resume, "selective", false, spec.overnight, !spec.overnight || countsRounds(spec, bounds));
  assert.match(field(form(night()), "rounds"), /^<label[^>]* hidden/);
  assert.match(field(form(night()), "cycles"), /value="".*placeholder="No fixed number"/);
  const capped = night();
  capped.limits.cycles = 20;
  assert.match(field(form(capped), "cycles"), /value="20"/);
  assert.match(field(form(night(), true), "cycles"), /value="".*placeholder="No fixed number"/);
  assert.match(field(form(capped, true), "cycles"), /placeholder="Keep \(20\)"/);
  assert.doesNotMatch(field(form(day()), "rounds"), /hidden/);
  assert.match(field(form(day()), "cycles"), /value="3"/);
  // A loop that goes on after a pass still counts its rounds, unless its route has a number.
  const endless = night();
  endless.edges.push({ from: "review", to: "plan", when: "pass" });
  const bounds = { "review>plan:pass": 1 };
  assert.doesNotMatch(field(form(endless, false, bounds), "rounds"), /hidden/);
  endless.edges.at(-1).max = 1;
  assert.match(field(form(endless, false, bounds), "rounds"), /hidden/);
});

test("fewer loop cycles than calls are his own limit, and the plan says so", () => {
  const flow = { spec: night(), history: [] };
  edit(flow, { before: { calls: "400" } });
  assert.equal(flow.spec.limits.cycles, undefined, "without a number they follow the calls");
  assert.equal(flow.spec.limits.rounds, 1, "a field that is not shown keeps its value");
  assert.match(page(flow.spec), /No fixed number of repairs/);
  edit(flow, { before: { cycles: "20" } });
  assert.equal(flow.spec.limits.cycles, 20);
  const html = page(flow.spec);
  assert.match(html, /Repairs go on while they make progress, up to 20 in total\. If one makes no progress/);
  assert.match(html, /Up to 20 repairs in total/);
  assert.doesNotMatch(html, /No fixed number/);
  edit(flow, { before: { cycles: "" } });
  assert.match(page(flow.spec), /No fixed number of repairs/, "a cleared field opens it again");
});

test("overnight the plan never calls the loop cycles repairs if its routes allow fewer", () => {
  const spec = night();
  spec.nodes = spec.nodes.filter((n) => !["recover", "repair"].includes(n.id));
  spec.edges = spec.edges.filter((e) => e.from !== "recover" && e.from !== "repair");
  for (const edge of spec.edges) if (edge.to === "recover") Object.assign(edge, { to: "build", max: 4 });
  assert.match(page(spec), /8 repairs in total/);
  spec.limits.cycles = 5;
  assert.match(page(spec), /5 repairs in total/);
});

test("the overnight box opens the usual number of repairs, in view", () => {
  // Three repairs are only the usual number, and so are the 30 cycles of a template.
  assert.deepEqual(edit({ spec: day(), history: [] }, { overnight: true, ...longer }), open);
  const saved = day();
  delete saved.limits.cycles;
  const flow = { spec: saved, history: [] };
  edit(flow, { before: { calls: "20", cycles: "30" } });
  assert.deepEqual(edit(flow, { overnight: true, ...longer }), open);
  // By day it needs a number again. In the form the one from before comes back.
  assert.deepEqual(edit(flow, { overnight: false }), [[3, 1], 3]);
  assert.match(page(flow.spec), /up to 3 repairs/);
  assert.equal(switchCycles({ spec: day() }, "", "3", false), "3");
  // A new plan has other usual numbers than the one before it. He set neither.
  const old = [JSON.stringify({ spec: day(3), selected: "" })];
  assert.deepEqual(edit({ spec: day(1), history: old, first: 1 }, { overnight: true, ...longer }), open);
});

test("the overnight box keeps a number of repairs that he named or set", () => {
  // His request says it.
  const named = { spec: day(5), history: [], repairsNamed: true };
  assert.deepEqual(edit(named, { overnight: true, ...longer }), [[5, 1], 5]);
  assert.match(page(named.spec), /up to 5 repairs/);
  assert.deepEqual(edit(named, { overnight: false }), [[5, 1], 5]);
  // A later message says it. The request does not change, but the plan does.
  const before = (spec) => [JSON.stringify({ spec, selected: "" })];
  const later = { spec: day(5), history: before(day(3)) };
  assert.deepEqual(edit(later, { overnight: true, ...longer }), [[5, undefined], 5]);
  assert.match(page(later.spec), /while they make progress, up to 5 in total/);
  const undone = { spec: day(5), history: before(day(3)) };
  undoHistory(undone);
  assert.deepEqual(edit(undone, { overnight: true, ...longer }), open);
  // He types it in this form, before or after the box. Even the usual number is his then.
  for (const [when, cycles] of [["before", "7"], ["after", "7"], ["after", "3"]]) {
    const flow = { spec: day(), history: [] };
    const more = { ...longer, [when]: { ...longer[when], cycles } };
    assert.deepEqual(edit(flow, { overnight: true, ...more }), [[undefined, undefined], Number(cycles)]);
    assert.match(page(flow.spec), new RegExp(`Up to ${cycles} repairs in total`));
    // It also holds by day, and in the next night.
    assert.deepEqual(edit(flow, { overnight: false }), [[Number(cycles), 1], Number(cycles)]);
    assert.deepEqual(edit(flow, { overnight: true, ...longer })[1], Number(cycles));
  }
  // He sets it for one route in the editor.
  const route = { spec: day(), history: before(day()) };
  route.spec.edges[3].max = 4;
  assert.deepEqual(edit(route, { overnight: true, ...longer }), [[4, undefined], undefined]);
});

test("the page passes on that his sentence names the number", () => {
  const models = ["codex:gpt-6.3-astra", "claude:sonnet"];
  assert.equal(flowProposal({ spec: night(), shape: [], repairs_named: true }, models).repairs_named, true);
  assert.equal(flowProposal({ spec: night(), shape: [] }, models).repairs_named, undefined);
});

test("with one tool the plan promises no second one", () => {
  const spec = night();
  for (const node of spec.nodes) delete node.other_tool;
  assert.match(page(spec), /If one makes no progress, the run sets that failure aside and goes on/);
});

// Both tools build a part. A builder repairs what was merged.
const split = () => {
  const [claude, codex] = ["claude:sonnet", "codex:gpt-5"];
  return { overnight: true, task: "Split the work and get this project working overnight.", repo: "/demo",
    nodes: [
      { id: "plan", kind: "plan", model: claude },
      { id: "build", kind: "build", model: claude, models: [claude, codex], takes: 2, split: true },
      { id: "merge", kind: "merge" },
      { id: "tests", kind: "check", command: "python3 -m unittest" },
      { id: "review", kind: "review", model: claude, other_tool: codex },
      { id: "deliver", kind: "deliver" },
      { id: "repair", kind: "build", model: claude, other_tool: codex },
    ],
    edges: [
      { from: "plan", to: "build", when: "always" }, { from: "build", to: "merge", when: "always" },
      { from: "merge", to: "tests", when: "always" }, { from: "tests", to: "review", when: "pass" },
      { from: "review", to: "deliver", when: "pass" }, { from: "tests", to: "repair", when: "fail" },
      { from: "review", to: "repair", when: "fail" }, { from: "repair", to: "tests" },
    ],
    limits: { minutes: 480, calls: 240, parallel: 2, rounds: 2, cycles: 240, retries: 1 } };
};
// The same work by day, without repairs once it is merged.
const byDay = () => {
  const spec = { ...split(), overnight: false };
  spec.nodes = spec.nodes.filter((n) => n.id !== "repair").map(({ other_tool, ...n }) => n);
  spec.edges = spec.edges.filter((e) => ![e.from, e.to].includes("repair"));
  return spec;
};

test("a split plan at night says who repairs the merged work and that both tools approve it", () => {
  const html = page(split());
  assert.match(html, /<dt>Repair<\/dt><dd>Claude Sonnet<\/dd>/);
  assert.match(html, /Repairs go on while they make progress\. If one makes no progress, Codex gpt-5 gets one try\./);
  assert.match(html, /No fixed number of repairs/);
  assert.doesNotMatch(html, /No repair loop|different provider/);
  assert.match(page(byDay()), /Acceptance requires a review from a different provider/);
  assert.match(page(byDay()), /No repair loop/);
});

test("attempts by both tools hand over to each other", () => {
  const spec = split();
  spec.nodes = spec.nodes.filter((n) => !["merge", "repair"].includes(n.id));
  delete spec.nodes[1].split;
  spec.edges = [{ from: "tests", to: "build", when: "fail" }];
  assert.match(page(spec), /If one makes no progress, the other tool gets one try\. If that fails too, the run sets/);
});

test("the overnight box gives merged work a repair step and takes it back", () => {
  const flow = { spec: byDay(), history: [] };
  const pending = (overnight) => ({ values: { minutes: "90", calls: "10" }, context: "selective", protect: "", overnight, dirty: true });
  commitPendingLimits(flow, pending(true), true);
  const ways = (spec) => spec.edges.filter((e) => [e.from, e.to].includes("repair")).map((e) => `${e.from} ${e.when || "always"} ${e.to}`).sort();
  assert.deepEqual(ways(flow.spec), ways(split()));
  assert.deepEqual(flow.spec.nodes, split().nodes);
  assert.ok(!flow.spec.edges.some((e) => e.max));
  commitPendingLimits(flow, pending(false), true);
  assert.deepEqual([flow.spec.nodes, flow.spec.edges], [byDay().nodes, byDay().edges]);
  // He asked for no repairs, so the box adds none.
  const none = { spec: { ...byDay(), named_limits: { repairs: 0 } }, history: [] };
  commitPendingLimits(none, pending(true), true);
  assert.ok(none.spec.overnight && !none.spec.nodes.some((n) => n.id === "repair"));
  // A plan that he is still editing can lack a builder or a check. Then there is nothing to add.
  for (const kind of ["build", "check"]) {
    const { nodes, edges } = byDay();
    const open = { spec: { ...byDay(), nodes: nodes.filter((n) => n.kind !== kind), edges }, history: [] };
    assert.equal(commitPendingLimits(open, pending(true), true).ok, true);
    assert.ok(open.spec.overnight && !open.spec.nodes.some((n) => n.id === "repair"));
  }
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
