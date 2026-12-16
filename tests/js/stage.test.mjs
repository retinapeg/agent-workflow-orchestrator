// Tests for the stage's own logic: the fold from an event log to a graph, and where the graph
// is placed. They run under Node (`node --test tests/js`); tests/test_stage_scripts.py runs
// them as part of the ordinary test suite.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  contextUsage,
  createRun,
  draftRun,
  feedAll,
  flatSeats,
  graphOf,
  jobLine,
  jsonIn,
  planPoints,
  primaryRejectionFinding,
  reviewerOf,
  testCounts,
  transcript,
} from "../../src/agent_arena/stage/graph.mjs";
import { densityFor, fit, layout } from "../../src/agent_arena/stage/layout.mjs";
import { activity, lastLine, money, person, plainMaths, seconds, shortPath } from "../../src/agent_arena/stage/people.mjs";

let seq = 0;
const at = () => `2026-12-14T10:00:${String(seq % 60).padStart(2, "0")}.000+00:00`;
const event = (agent, kind, data = {}) => ({ seq: (seq += 1), time: at(), agent, kind, ...data });
test("resume records the running revision and counts shared context per step", () => {
  const start = event("run", "run_started", { mode: "flow", spec: { limits: { calls: 1 } }, implementation: { commit: "first" } });
  const run = createRun();
  feedAll(run, [
    start,
    event("run", "step_started", { step: "plan", context: { chars: 50, ids: ["a"], sizes: { a: 35 }, of: 2 } }),
    event("run", "run_resumed", { implementation: { commit: "second" }, limits: { calls: 3 } }),
    event("run", "step_started", { step: "build", lane: "b1", context: { chars: 89, ids: ["a","b"], sizes: { a: 35, b: 39 }, of: 2 } }),
    event("run", "step_started", { step: "tests" }),
  ]);
  assert.equal(start.spec.limits.calls, 1);
  assert.equal(run.meta.spec.limits.calls, 3);
  assert.equal(run.implementation.commit, "second");
  const { chars, repeated, deliveries } = contextUsage(run.steps);
  assert.deepEqual([chars, repeated, deliveries.length], [139, 35, 2]);
  assert.deepEqual(deliveries[1], { step: "build", visit: 1, lane: "b1", ids: ["a", "b"], of: 2 });
});
const started = (agent, model, extra = {}) => event(agent, "agent_started", { provider: model.split(":")[0], model: model.split(":")[1] || "", parent: null, task: "the task", ...extra });
const finished = (agent, text, extra = {}) => event(agent, "agent_finished", { ok: true, text, error: null, calls: [{ input: 10, output: 5 }], cost_usd: "0.01", duration_seconds: 2, ...extra });
const check = (name, status, round, detail = "") => event("run", "check", { name, status, round, detail });

const ASTRA = "codex:gpt-6.2-astra";
const SONNET = "claude:sonnet";

function buildStart(extra = {}) {
  return event("run", "run_started", {
    mode: "build",
    name: "shop",
    repo: "/tmp/shop",
    branch: "team/run-b1",
    base: "abc1234",
    rounds: 3,
    builders: 2,
    task: "Add a discount.",
    checks: ["tests"],
    team: [ASTRA, SONNET],
    planner: "claude:opus",
    reviewers: [ASTRA, SONNET],
    ...extra,
  });
}

function nodes(graph) {
  const out = new Map();
  const walk = (node) => {
    out.set(node.id, node);
    if (node.kind === "group") {
      if (node.lead) walk(node.lead);
      node.members.forEach(walk);
    }
  };
  graph.columns.flat().forEach(walk);
  return out;
}

test("a team build is drawn as a plan, a take for each builder and a place for the result", () => {
  const run = feedAll(createRun("run"), [buildStart(), started("plan", "claude:opus"), event("plan", "tool", { name: "Read", detail: "/x/work/shop.py" })]);
  const graph = graphOf(run, true);
  assert.equal(graph.mode, "build");
  assert.equal(graph.state, "running");
  assert.deepEqual(graph.columns.map((column) => column.map((node) => node.id)), [["you"], ["plan"], ["b1", "b2"], ["result"]]);
  const all = nodes(graph);
  assert.equal(all.get("plan").state, "working");
  assert.deepEqual(all.get("plan").now, ["Reading shop.py"]);
  assert.equal(all.get("b1").phase, "waiting");
  assert.deepEqual(all.get("b1.builder").now, ["Waiting for the plan"]);
  // Each take is reviewed by a model from the other family, as the engine does it.
  assert.equal(all.get("b1.reviewer").model, SONNET);
  assert.equal(all.get("b2.reviewer").model, ASTRA);
  assert.equal(all.get("result").state, "open");
});

test("failed checks and a refused review send the work back, and the graph says why", () => {
  const events = [
    buildStart(),
    started("plan", "claude:opus"),
    finished("plan", "1. Add the function\n2. Test it"),
    started("b1.round-1", ASTRA),
    started("b2.round-1", SONNET),
    finished("b1.round-1", "Done."),
    check("b1.tests", "FAIL", 1, "exit 1: 3 failed, 44 passed in 0.52s"),
    started("b1.round-2", ASTRA),
    finished("b2.round-1", "Done."),
    check("b2.tests", "PASS", 1, "47 passed in 0.50s"),
    started("b2.review-1", ASTRA),
  ];
  let all = nodes(graphOf(feedAll(createRun("run"), events), true));
  assert.equal(all.get("plan.text").points.length, 2);
  assert.equal(all.get("b1").phase, "building");
  assert.equal(all.get("b1").round, 2);
  assert.equal(all.get("b1").back, "A check failed");
  assert.equal(all.get("b1.builder").state, "working");
  assert.equal(all.get("b2").phase, "reviewing");
  assert.equal(all.get("b2.builder").state, "waiting");
  assert.deepEqual(all.get("b2.tests").counts, { passed: 47, total: 47 });
  assert.equal(all.get("b2.reviewer").state, "working");

  events.push(finished("b2.review-1", 'Here: {"approved": false, "findings": ["The discount can go below zero."]}'));
  all = nodes(graphOf(feedAll(createRun("run"), events), true));
  assert.equal(all.get("b2").phase, "back");
  assert.equal(all.get("b2.reviewer").verdict, "back");
  assert.equal(all.get("b2.review").under, "b2.reviewer"); // what it sent back stands under it
  assert.equal(all.get("b2.review").text, "The discount can go below zero.");
  const sent = layout(graphOf(feedAll(createRun("run"), events), true));
  checkPlacement(sent);
  const seatBox = sent.byId.get("b2.reviewer");
  const noteBox = sent.byId.get("b2.review");
  assert.equal(seatBox.mode, "line"); // a reviewer is a small seat; the builder is the tile
  assert.ok(noteBox.x === seatBox.x && noteBox.y > seatBox.y + seatBox.h);
  assert.equal(all.get("b2.reviewer").said, "The discount can go below zero.");
  assert.equal(all.get("b2").back, "The reviewer sent it back");
});

test("reviewer text alone cannot turn a failed, missing or stale verdict into approval", () => {
  const start = [buildStart(), started("b1.round-1", ASTRA), finished("b1.round-1", "Done."),
    { ...check("b1.tests", "PASS", 1), revision: "tested" }, started("b1.review-1", SONNET)];
  for (const end of [
    finished("b1.review-1", "not JSON"),
    finished("b1.review-1", '{"approved": true, "findings": []}', { ok: false, error: "exit 7" }),
    finished("b1.review-1", '{"approved": true, "findings": ["broken"]}'),
    finished("b1.review-1", '{"approved": true, "findings": []}'),
  ]) {
    const all = nodes(graphOf(feedAll(createRun("run"), [...start, end]), true));
    assert.notEqual(all.get("b1.reviewer").verdict, "approved");
    assert.notEqual(all.get("b1").phase, "passed");
  }
  const events = [...start, finished("b1.review-1", '{"approved": true, "findings": []}'),
    event("b1.review-1", "review", { approved: true, findings: [], revision: "other" })];
  const graph = () => nodes(graphOf(feedAll(createRun("run"), events), true));
  assert.notEqual(graph().get("b1.reviewer").verdict, "approved");
  events.push(event("b1.review-1", "review", { approved: true, findings: [], revision: "tested" }));
  assert.equal(graph().get("b1.reviewer").verdict, "approved");
  events.push(started("b1.round-2", ASTRA));
  assert.notEqual(graph().get("b1.reviewer").verdict, "approved");
});

test("when the run ends, the chosen take and what became of the others come from the engine", () => {
  const events = [
    buildStart(),
    started("b1.round-1", ASTRA),
    finished("b1.round-1", "Done."),
    check("b1.tests", "PASS", 1),
    started("b1.review-1", SONNET),
    finished("b1.review-1", '{"approved": true, "findings": []}'),
    started("b2.round-1", SONNET),
    finished("b2.round-1", "Half way.", { ok: false, error: "stopped" }),
    event("run", "run_finished", {
      ok: true,
      stopped: false,
      state: "passed",
      final: "passed",
      branch: "team/run-b1",
      files_changed: 2,
      attempts: [
        { builder: "b1", agent: ASTRA, state: "passed", reason: "all checks passed in round 1", rounds: 1, branch: "team/run-b1", files_changed: 2 },
        { builder: "b2", agent: SONNET, state: "failing", reason: "stopped: another builder passed first", rounds: 1, branch: "team/run-b2", files_changed: 1 },
      ],
    }),
  ];
  const graph = graphOf(feedAll(createRun("run"), events), false);
  const all = nodes(graph);
  assert.equal(graph.state, "done");
  assert.equal(all.get("b1").chosen, true);
  assert.equal(all.get("b1").phase, "passed");
  assert.equal(all.get("b2").phase, "beaten");
  assert.equal(all.get("b2.builder").state, "stopped");
  assert.equal(all.get("result").state, "chosen");
  assert.equal(all.get("result").take, "b1");
  assert.equal(graph.totals.calls, 3);
  assert.ok(graph.links.some((link) => link.from === "b1" && link.kind === "chosen"));
});

test("what is said to a builder is delivered, then answered for; a setting waits for its round", () => {
  const events = [buildStart(), started("b1.round-1", ASTRA, { effort: "low" }), started("b2.round-1", SONNET)];
  const said = [
    { id: "n1", kind: "note", to: "b1", value: "Use http.client.", time: at() },
    { id: "n2", kind: "note", to: "all", value: "Keep it small.", time: at() },
    { id: "e1", kind: "effort", to: "b1", value: "high", time: at() },
    { id: "s2", kind: "stop", to: "b2", value: "", time: at() },
  ];
  let all = nodes(graphOf(feedAll(createRun("run"), events), true, said));
  assert.equal(all.get("b1.builder").effort, "low");
  assert.deepEqual(all.get("b1.builder").notes.map((note) => [note.id, note.state]), [["n1", "delivered"], ["n2", "delivered"]]);
  assert.deepEqual(all.get("b1.builder").waiting.map((item) => [item.kind, item.value]), [["effort", "high"]]);
  assert.deepEqual(all.get("b2.builder").notes.map((note) => note.id), ["n2"]);
  assert.equal(all.get("b2").stopping, true);
  assert.equal(all.get("b1").stopping, false);

  const receipt = (re, seat, state, what = "note") => event("run", "note", { re, seat, state, what, round: 2, message: "" });
  events.push(finished("b1.round-1", "Done."), check("b1.tests", "FAIL", 1), receipt("n1", "b1", "read"), receipt("n2", "b1", "read"), receipt("e1", "b1", "applied", "effort"), started("b1.round-2", "codex:another", { effort: "high" }));
  all = nodes(graphOf(feedAll(createRun("run"), events), true, said));
  assert.deepEqual(all.get("b1.builder").notes.map((note) => [note.state, note.round]), [["read", 2], ["read", 2]]);
  assert.deepEqual(all.get("b1.builder").waiting, []);
  assert.equal(all.get("b1.builder").effort, "high");
  assert.equal(all.get("b1.builder").model, "codex:another"); // who builds changed with the round
  assert.equal(all.get("b2.builder").notes[0].state, "delivered"); // b2 has not answered for it yet
  // A take stopped on its own shows as stopped at once, while the run goes on.
  const halted = nodes(graphOf(feedAll(createRun("run"), [...events, event("run", "note", { re: "stop", seat: "b2", state: "stopped", what: "stop", message: "stopped by you" })]), true, said));
  assert.equal(halted.get("b2").phase, "stopped");
  assert.equal(halted.get("b2.builder").state, "stopped");
  assert.equal(halted.get("b1").phase, "building");
  // A run that has gone never read what was still waiting.
  all = nodes(graphOf(feedAll(createRun("run"), events), false, said));
  assert.equal(all.get("b2.builder").notes[0].state, "missed");
  assert.equal(all.get("b2").stopping, false);
});

test("effort before the run starts is shown on the seat it was set for", () => {
  const request = { mode: "build", text: "x", agent: `${ASTRA},${SONNET}`, plan: "claude:opus", review: SONNET, builders: 2, rounds: 3, checks: "tests=make test", effort: "medium", efforts: { plan: "high", b2: "low" } };
  const all = nodes(graphOf(draftRun({ request })));
  assert.deepEqual(["plan", "b1.builder", "b2.builder", "b1.reviewer"].map((id) => all.get(id).effort), ["high", "medium", "low", ""]);
  assert.deepEqual(["plan", "b1.builder", "b1.reviewer"].map((id) => all.get(id).seat), ["plan", "b1", "review"]);
});

test("a log that stops with no ending is a run that was cut short, not one still working", () => {
  const run = feedAll(createRun("run"), [buildStart({ builders: 1, team: [ASTRA], planner: null, reviewers: [] }), started("round-1", ASTRA)]);
  assert.equal(graphOf(run, true).state, "running");
  const graph = graphOf(run, false);
  assert.equal(graph.state, "interrupted");
  const all = nodes(graph);
  assert.equal(all.get("b1").title, "The work");
  assert.equal(all.get("b1").phase, "stopped");
  assert.equal(all.has("b1.reviewer"), false);
  assert.equal(all.get("b1.builder").state, "stopped");
  assert.deepEqual(all.get("b1.builder").now, []);
  assert.equal(all.get("result").state, "none");
  assert.equal(all.get("result").stopped, true);
  assert.equal(all.get("result").take, "b1"); // what it had done can still be looked at
  assert.match(all.get("result").why, /cut short/);

  // Stopped on purpose: the engine says so, and its raw line is not shown to the person.
  feedAll(run, [event("run", "run_finished", { ok: false, stopped: true, state: "stopped", final: "stopped: stopped before it finished · branch team/run", branch: "team/run" })]);
  const stopped = nodes(graphOf(run, false)).get("result");
  assert.equal(stopped.stopped, true);
  assert.doesNotMatch(stopped.why, /team\/run/);
});

function swarmStart(tree) {
  return event("run", "run_started", { mode: "swarm", question: "Why?", layers: [1, 3], tree });
}

function tree(workers, model = SONNET) {
  const [provider, name] = model.split(":");
  const rows = [
    { id: "lead", role: "lead", layer: 0, parent: null, provider, model: name },
    { id: "lead:plan", role: "plan", layer: 0, parent: "lead", provider, model: name },
  ];
  for (let index = 1; index <= workers; index += 1) rows.push({ id: `lead.${index}`, role: "worker", layer: 1, parent: "lead", provider, model: name });
  return rows;
}

test("a swarm is a lead, its team and the answer; the lead's two calls are one seat", () => {
  const events = [swarmStart(tree(3)), started("lead:plan", SONNET, { parent: "lead" }), finished("lead:plan", '{"subtasks": ["a", "b", "c"]}'), started("lead.1", SONNET), started("lead.2", SONNET), finished("lead.1", "Part one.")];
  let graph = graphOf(feedAll(createRun("s"), events), true);
  let all = nodes(graph);
  assert.deepEqual(graph.columns.map((column) => column.map((node) => node.id)), [["you"], ["lead"], ["team:lead"], ["answer"]]);
  assert.equal(all.get("lead").state, "waiting");
  assert.deepEqual(all.get("lead").now, ["Waiting for 2 of 3 reports"]);
  assert.equal(all.get("lead").said, ""); // its plan is not its answer
  assert.equal(all.get("lead.1").state, "done");
  assert.equal(all.get("lead.2").state, "working");
  assert.equal(all.get("lead.3").state, "waiting");
  assert.equal(all.get("answer").state, "open");

  events.push(finished("lead.2", "Part two."), started("lead.3", SONNET), finished("lead.3", "Part three."), started("lead", SONNET), finished("lead", "Because."), event("run", "check", { name: "count", status: "PASS", detail: "" }), event("run", "run_finished", { ok: true, stopped: false, final: "Because." }));
  graph = graphOf(feedAll(createRun("s"), events), false);
  all = nodes(graph);
  assert.equal(all.get("lead").state, "done");
  assert.equal(all.get("lead").said, "Because.");
  assert.equal(all.get("lead").calls, 2);
  assert.equal(all.get("answer").text, "Because.");
  assert.deepEqual(all.get("answer").checks, [{ name: "count", status: "PASS", detail: "" }]);
});

test("an agent that is started again keeps its earlier work and counts as working", () => {
  const run = feedAll(createRun("s"), [swarmStart(tree(1)), started("lead.1", SONNET), finished("lead.1", "```python run\nprint(1)\n```"), event("lead.1", "code", { code: "print(1)", output: "1", exit_code: 0 }), started("lead.1", SONNET)]);
  const all = nodes(graphOf(run, true));
  assert.equal(all.get("lead.1").state, "working");
  const again = run.agents.get("lead.1");
  assert.equal(again.calls, 1);
  feedAll(run, [finished("lead.1", "It prints 1.")]);
  assert.equal(run.agents.get("lead.1").calls, 2);
  assert.equal(run.agents.get("lead.1").cost.toFixed(2), "0.02");
  const parts = transcript(run, nodes(graphOf(run, true)).get("lead.1")).map((part) => part.kind);
  assert.deepEqual(parts, ["start", "code", "again", "end"]);
});

test("side-by-side answers name their models once the agents have started", () => {
  const events = [event("run", "run_started", { mode: "ask", agents: ["claude-1", "codex-2"] }), started("claude-1", SONNET, { task: "Why is the sky blue?" })];
  const graph = graphOf(feedAll(createRun("a"), events), true);
  const seats = flatSeats(graph.columns.flat());
  assert.deepEqual(seats.map((seat) => [seat.id, seat.who.name, seat.state]), [
    ["claude-1", "Claude Sonnet", "working"],
    ["codex-2", "Codex", "waiting"],
  ]);
  assert.equal(graph.columns[0][0].text, "Why is the sky blue?");
});

test("a proposal is the same graph with nobody at work, and empty seats for what could be added", () => {
  const proposal = { request: { mode: "build", text: "Add a discount.", repo: "/tmp/shop", agent: ASTRA, plan: "", review: "", builders: 1, rounds: 4, checks: "tests=python -m pytest -q" } };
  const graph = graphOf(draftRun(proposal));
  const all = nodes(graph);
  assert.equal(graph.state, "draft");
  // One agent on its own is shown as just that: you, the agent and what must pass.
  assert.deepEqual([...all.keys()], ["you", "b1", "b1.builder", "b1.tests"]);
  assert.equal(all.get("b1").alone, true);
  assert.equal(all.get("b1.builder").state, "planned");
  assert.equal(all.get("b1.builder").slot, "agent:0");
  assert.deepEqual(all.get("b1.tests").names, ["tests"]);

  // Nothing asked yet: no card for words that have not been said.
  const silent = graphOf(draftRun({ request: { ...proposal.request, text: "" } }));
  assert.deepEqual(silent.columns.map((column) => column.map((node) => node.id)), [["b1"]]);
  assert.deepEqual(silent.links, []);

  const team = graphOf(draftRun({ request: { mode: "build", text: "x", agent: `${ASTRA},${SONNET}`, plan: "claude:opus", review: `${ASTRA},${SONNET}`, builders: 2, rounds: 3, checks: "tests=make test\nlint=make lint" } }));
  const seats = nodes(team);
  assert.equal(seats.get("result").state, "open"); // several takes: the place the chosen one will stand
  assert.equal(seats.get("plan").slot, "plan");
  assert.equal(seats.get("b2.reviewer").model, ASTRA);
  assert.deepEqual(seats.get("b1.tests").names, ["tests", "lint"]);

  const swarm = graphOf(draftRun({ request: { mode: "swarm", text: "Why?", layers: "1,3" }, tree: tree(3).filter((row) => row.role !== "plan") }));
  assert.equal(flatSeats(swarm.columns.flat()).length, 4);
  const ask = graphOf(draftRun({ request: { mode: "ask", text: "Why?", agents: `${SONNET} ${ASTRA}` } }));
  assert.deepEqual(flatSeats(ask.columns.flat()).map((seat) => seat.slot), ["ask:0", "ask:1"]);
});

test("small readings of what models and checks print", () => {
  assert.equal(reviewerOf(ASTRA, [ASTRA, SONNET]), SONNET);
  assert.equal(reviewerOf(ASTRA, [ASTRA]), ASTRA);
  assert.equal(reviewerOf(ASTRA, []), "");
  assert.deepEqual(testCounts("exit 1: 3 failed, 44 passed in 0.52s"), { passed: 44, total: 47 });
  assert.equal(testCounts("OK"), null);
  assert.deepEqual(jsonIn('ok ```json\n{"approved": true}\n```'), { approved: true });
  assert.equal(jsonIn("no json here"), null);
  assert.deepEqual(planPoints("## Plan\n1. One\n- **Two**\ntext"), ["One", "Two"]);
});

test("models are named as people say them, and tool use reads as a sentence", () => {
  assert.equal(person("claude:sonnet").name, "Claude Sonnet");
  assert.equal(person("codex:gpt-6.2-astra").short, "Astra 6.2");
  assert.equal(person("codex:gpt-6.3-astra").name, "GPT-6.3 Astra");
  assert.equal(person("claude:fable").name, "Claude Fable");
  assert.equal(person("codex:default").name, "Codex");
  assert.equal(person("codex:default").key, "plain");
  assert.equal(person("openai:gpt-x").name, "OpenAI (API) gpt-x");
  assert.equal(shortPath("/Users/me/.team/runs/r/b1/work/src/app/main.py"), "…/app/main.py");
  assert.equal(activity("Edit", "/r/work/a.py, /r/work/b.py"), "Editing a.py and 1 more");
  assert.equal(activity("shell", "/bin/zsh -lc 'python3 -m unittest -q'"), "Running python3 -m unittest -q");
  assert.equal(lastLine("# Heading\n\n- the last point\n```"), "the last point");
  assert.equal(seconds(42), "42 s");
  assert.equal(seconds(3725), "1 h 2 min");
  assert.equal(money("0.189"), "$0.19");
  assert.equal(money("0.004"), "$<0.01");
  assert.equal(money(null), "");
});

// ---------------------------------------------------------------- where things stand

function overlaps(a, b) {
  return a.x < b.x + b.w - 0.5 && b.x < a.x + a.w - 0.5 && a.y < b.y + b.h - 0.5 && b.y < a.y + a.h - 0.5;
}

function checkPlacement(placed) {
  const byParent = new Map();
  for (const box of placed.boxes) {
    assert.ok(box.x >= -0.5 && box.y >= -0.5 && box.x + box.w <= placed.width + 0.5 && box.y + box.h <= placed.height + 0.5, `${box.id} is inside the picture`);
    if (!byParent.has(box.parent)) byParent.set(box.parent, []);
    byParent.get(box.parent).push(box);
    if (box.parent) {
      const parent = placed.byId.get(box.parent);
      assert.ok(box.x >= parent.x && box.y >= parent.y && box.x + box.w <= parent.x + parent.w + 0.5 && box.y + box.h <= parent.y + parent.h + 0.5, `${box.id} is inside ${parent.id}`);
    }
  }
  for (const siblings of byParent.values()) {
    for (let first = 0; first < siblings.length; first += 1) {
      for (let second = first + 1; second < siblings.length; second += 1) {
        assert.ok(!overlaps(siblings[first], siblings[second]), `${siblings[first].id} and ${siblings[second].id} do not overlap`);
      }
    }
  }
}

test("two agents get room; nothing overlaps and everything is inside its group", () => {
  const graph = graphOf(feedAll(createRun("run"), [buildStart()]), true);
  const placed = layout(graph);
  checkPlacement(placed);
  assert.equal(placed.byId.get("b1.builder").mode, "tile");
  assert.equal(placed.loops.length, 2); // each take shows its way back
  assert.equal(placed.strokes.length, graph.links.length);
  const lone = layout(graphOf(feedAll(createRun("a"), [event("run", "run_started", { mode: "ask", agents: ["claude-1"] }), started("claude-1", SONNET)]), true));
  assert.equal(lone.byId.get("claude-1").mode, "hero");
  // One builder on its own stands on the stage without a frame, and large.
  const solo = layout(graphOf(feedAll(createRun("run"), [buildStart({ builders: 1, team: [ASTRA], planner: null, reviewers: [] }), started("round-1", ASTRA)]), true));
  checkPlacement(solo);
  assert.equal(solo.byId.get("b1").mode, "bare");
  assert.equal(solo.byId.get("b1.builder").mode, "hero");
  assert.equal(solo.loops.length, 0);
});

test("a hundred and twenty agents still fit in a picture, a dot each, and fold to one line", () => {
  const graph = graphOf(feedAll(createRun("s"), [swarmStart(tree(120))]), true);
  const placed = layout(graph);
  checkPlacement(placed);
  assert.equal(placed.byId.get("lead.7").mode, "dot");
  assert.ok(placed.width < 1500 && placed.height < 700, `${placed.width} by ${placed.height}`);
  const lines = layout(graph, { density: new Map([["team:lead", "line"]]) });
  checkPlacement(lines);
  assert.equal(lines.byId.get("lead.7").mode, "line");
  const folded = layout(graph, { folded: new Set(["team:lead"]) });
  assert.equal(folded.byId.get("team:lead").mode, "folded");
  assert.equal(folded.byId.has("lead.7"), false);
  assert.ok(folded.height < 200);
});

test("many takes become slim rows, and teams of teams nest", () => {
  const team = Array.from({ length: 8 }, (_, index) => (index % 2 ? SONNET : ASTRA));
  const many = layout(graphOf(feedAll(createRun("run"), [buildStart({ builders: 8, team })]), true));
  checkPlacement(many);
  assert.equal(many.byId.get("b3").mode, "slim");
  assert.equal(many.loops.length, 0);

  const rows = [
    { id: "lead", role: "lead", layer: 0, parent: null, provider: "claude", model: "opus" },
    { id: "lead:plan", role: "plan", layer: 0, parent: "lead", provider: "claude", model: "opus" },
  ];
  for (let sub = 1; sub <= 10; sub += 1) {
    rows.push({ id: `lead.${sub}`, role: "sub-lead", layer: 1, parent: "lead", provider: "claude", model: "sonnet" });
    rows.push({ id: `lead.${sub}:plan`, role: "plan", layer: 1, parent: `lead.${sub}`, provider: "claude", model: "sonnet" });
    for (let worker = 1; worker <= 10; worker += 1) rows.push({ id: `lead.${sub}.${worker}`, role: "worker", layer: 2, parent: `lead.${sub}`, provider: "codex", model: "gpt-6.2-astra" });
  }
  const graph = graphOf(feedAll(createRun("s"), [swarmStart(rows)]), true);
  assert.equal(graph.seats.length, 111);
  const nested = layout(graph, { aspect: 1.6 });
  checkPlacement(nested);
  assert.equal(nested.byId.get("team:lead.4").kind, "group");
  assert.equal(nested.byId.get("lead.4").parent, "team:lead.4"); // a sub-lead stands in its own team
  // In a crowd a team of ten is a dot each; on its own it would be a line each.
  assert.equal(nested.byId.get("lead.4.9").mode, "dot");
  assert.equal(layout(graph, { density: new Map([["team:lead.4", "line"]]) }).byId.get("lead.4.9").mode, "line");
  assert.ok(nested.width / nested.height > 0.8 && nested.width / nested.height < 3.2, "the teams wrap into a picture, not a column");
  // The ten teams wrap into several stacks, so one stroke goes in and one comes out.
  assert.deepEqual(nested.strokes.map((stroke) => stroke.id), ["you>lead", "lead>column:2", "column:2>answer"]);
});

test("the work flows down a window that is taller than it is wide", () => {
  const graph = graphOf(feedAll(createRun("run"), [buildStart()]), true);
  const wide = layout(graph, { free: { w: 1400, h: 600 } });
  assert.equal(wide.flow, "across");
  const square = layout(graph, { free: { w: 720, h: 680 } });
  assert.equal(square.flow, "down");
  checkPlacement(square);
  const fits = (placed, free) => Math.min(free.w / placed.width, free.h / placed.height);
  assert.ok(fits(square, { w: 720, h: 680 }) > fits(layout(graph, { flow: "across", free: { w: 720, h: 680 } }), { w: 720, h: 680 }) + 0.2);
  // you and the plan stand side by side at the top, the takes under them, the result at the foot
  const you = square.byId.get("you");
  const plan = square.byId.get("plan");
  const take = square.byId.get("b1");
  const result = square.byId.get("result");
  assert.ok(plan.x > you.x + you.w && take.y > plan.y + plan.h && result.y > square.byId.get("b2").y);
  // One stroke reaches the takes and one leaves them: none runs across a take to the next.
  assert.deepEqual(square.strokes.map((stroke) => stroke.id), ["you>plan", "plan>column:2", "column:2>result"]);
});

test("density follows the size of a group unless the person chose", () => {
  assert.equal(densityFor(3), "tile");
  assert.equal(densityFor(12), "line");
  assert.equal(densityFor(80), "dot");
  assert.equal(densityFor(80, "line"), "line");
  assert.equal(densityFor(10, "", 111), "dot");
  assert.equal(densityFor(3, "", 111), "tile");
  const view = fit({ width: 2000, height: 500 }, { x: 100, y: 60, w: 1000, h: 600 });
  assert.equal(view.k, 0.5);
  assert.equal(view.x, 100);
  assert.equal(view.y, 60 + (600 - 250) / 2);
});

test("a workflow that finished unverified is not a pass or a failure, and one carried on has not ended", () => {
  const log = [
    event("run", "run_started", { mode: "flow", task: "What is six times seven?", spec: { nodes: [{ id: "answer", kind: "agent", model: SONNET }], edges: [] } }),
    event("run", "step_started", { step: "answer", type: "agent", lane: "", visit: 1, model: SONNET }),
    started("answer-1", SONNET, { step: "answer", lane: "", visit: 1 }),
    finished("answer-1", "42"),
    event("run", "step_finished", { step: "answer", type: "agent", lane: "", visit: 1, outcome: "pass" }),
    event("run", "run_finished", { ok: false, stopped: false, state: "unverified", reason: "finished; nothing in this workflow had to pass" }),
  ];
  const run = feedAll(createRun("r"), log);
  assert.equal(graphOf(run, false).state, "unverified");
  feedAll(run, [event("run", "run_resumed", { pid: 1 })]);
  assert.equal(graphOf(run, true).state, "running");
  feedAll(run, [event("run", "run_finished", { ok: true, stopped: false, state: "passed" })]);
  assert.equal(graphOf(run, false).state, "done");
});

// ---------------------------------------------------------------- a workflow

const step = (name, type, lane, visit, extra = {}) => event("run", "step_started", { step: name, type, lane, visit, model: "", effort: null, job: "", ...extra });
const stepDone = (name, type, lane, visit, outcome, detail = "") => event("run", "step_finished", { step: name, type, lane, visit, outcome, detail });
const inStep = (name, lane, visit) => ({ step: name, lane, visit });

const SHOP = {
  nodes: [
    { id: "plan", kind: "plan", model: SONNET },
    { id: "build", kind: "build", model: ASTRA, takes: 2 },
    { id: "tests", kind: "check", command: "pytest -q" },
    { id: "review", kind: "review", model: SONNET },
    { id: "deliver", kind: "deliver" },
  ],
  edges: [
    { from: "plan", to: "build", when: "always" },
    { from: "build", to: "tests", when: "always" },
    { from: "tests", to: "review", when: "pass" },
    { from: "tests", to: "build", when: "fail", max: 3 },
    { from: "review", to: "deliver", when: "pass" },
    { from: "review", to: "build", when: "fail", max: 2 },
  ],
};

function shopStart() {
  return event("run", "run_started", { mode: "flow", task: "Add discount()", repo: "/tmp/shop", branch: "team/r", base: "abc1234", spec: SHOP, lanes: ["b1", "b2"], bounds: { "tests>build:fail": 3, "review>build:fail": 2 } });
}

test("a workflow is drawn from its own description before anything has happened", () => {
  const graph = graphOf(feedAll(createRun("r"), [shopStart()]), true);
  assert.equal(graph.mode, "flow");
  assert.deepEqual(graph.columns.map((column) => column.map((node) => node.id)), [["you"], ["t.plan"], ["b1", "b2"], ["result"]]);
  const take = graph.columns[2][0];
  assert.deepEqual([take.type, take.title, take.phase, take.alone], ["take", "Take A", "waiting", false]);
  assert.deepEqual(take.members.map((member) => [member.id, member.kind, member.role || ""]), [["b1.build", "seat", "builds"], ["b1.tests", "tests", ""], ["b1.review", "seat", "reviews"]]);
  assert.equal(graph.columns[3][0].state, "open");
  assert.deepEqual(graph.links.map((link) => `${link.from}>${link.to}`), ["you>t.plan", "t.plan>b1", "t.plan>b2", "b1>result", "b2>result"]);
});

test("each take shows where it is: building, a failed check going back, a refused review, and the one delivered", () => {
  const log = [
    shopStart(),
    step("plan", "plan", "", 1, { model: SONNET }),
    started("plan-1", SONNET, inStep("plan", "", 1)),
    finished("plan-1", "1. Add discount\n2. Test it"),
    stepDone("plan", "plan", "", 1, "pass"),
    step("build", "build", "b1", 1, { model: ASTRA }),
    step("build", "build", "b2", 1, { model: ASTRA }),
    started("b1.build-1", ASTRA, inStep("build", "b1", 1)),
    started("b2.build-1", ASTRA, inStep("build", "b2", 1)),
    finished("b1.build-1", "done"),
    stepDone("build", "build", "b1", 1, "pass", "2 file(s) changed"),
    step("tests", "check", "b1", 1),
    event("run", "check", { name: "b1.tests", status: "FAIL", detail: "exit 1: 1 failed, 3 passed", round: 1, ...inStep("tests", "b1", 1) }),
    stepDone("tests", "check", "b1", 1, "fail", "exit 1"),
  ];
  const run = feedAll(createRun("r"), log);
  let graph = graphOf(run, true);
  let [a, b] = graph.columns[2];
  assert.deepEqual([a.phase, a.back, a.round, a.rounds], ["back", "A check failed", 1, 6]);
  assert.equal(b.phase, "building");
  assert.deepEqual([b.members[0].state, a.members[1].state, a.members[1].counts.passed], ["working", "failing", 3]);
  assert.equal(graph.columns[1][1].kind, "plan"); // the plan stands beside its author

  feedAll(run, [
    step("build", "build", "b1", 2, { model: ASTRA }),
    started("b1.build-2", ASTRA, inStep("build", "b1", 2)),
    finished("b1.build-2", "fixed"),
    stepDone("build", "build", "b1", 2, "pass"),
    step("tests", "check", "b1", 2),
    event("run", "check", { name: "b1.tests", status: "PASS", detail: "4 passed", round: 2 }),
    stepDone("tests", "check", "b1", 2, "pass"),
    step("review", "review", "b1", 1, { model: SONNET }),
    started("b1.review-1", SONNET, inStep("review", "b1", 1)),
    finished("b1.review-1", '{"approved": false, "findings": ["It commits __pycache__."]}'),
    stepDone("review", "review", "b1", 1, "fail", "It commits __pycache__."),
  ]);
  graph = graphOf(run, true);
  [a] = graph.columns[2];
  assert.deepEqual([a.phase, a.back, a.round], ["back", "It was sent back", 2]);
  assert.match(a.members[0].part, /visit 2 of 6/);
  const judge = a.members.find((member) => member.id === "b1.review");
  assert.deepEqual([judge.verdict, judge.said, judge.state], ["back", "It commits __pycache__.", "done"]);
  assert.equal(a.members[a.members.length - 1].kind, "review"); // what it sent back, under it

  feedAll(run, [
    event("run", "run_finished", {
      ok: true, stopped: false, state: "passed", reason: "every gate passed (tests, review)", branch: "team/r-b1", files_changed: 3,
      gates: { tests: "pass", review: "pass" },
      lanes: [{ lane: "b1", state: "parked", reason: "", branch: "team/r-b1", builds: 3 }, { lane: "b2", state: "lost", reason: "stopped: another take got there first", branch: "team/r-b2", builds: 1 }],
    }),
  ]);
  graph = graphOf(run, false);
  [a, b] = graph.columns[2];
  assert.deepEqual([a.phase, a.chosen, a.branch, b.phase, b.chosen], ["passed", true, "team/r-b1", "beaten", false]);
  const result = graph.columns[3][0];
  assert.deepEqual([result.state, result.title, result.files, result.take], ["chosen", "Take A is chosen", 3, "b1"]);
  assert.deepEqual([graph.state, graph.outcome], ["done", "passed"]);
});

test("a workflow reviewer error and an approval before repair never show a pass", () => {
  const run = feedAll(createRun("r"), [shopStart(),
    step("review", "review", "b1", 1), stepDone("review", "review", "b1", 1, "error", "no verdict")]);
  const take = () => nodes(graphOf(run, true));
  assert.equal(take().get("b1").phase, "failing");
  feedAll(run, [step("review", "review", "b1", 2), stepDone("review", "review", "b1", 2, "pass")]);
  assert.equal(take().get("b1.review").verdict, "approved");
  feedAll(run, [step("build", "build", "b1", 2)]);
  assert.notEqual(take().get("b1.review").verdict, "approved");
});

test("a step cut short by a kill and done again is one visit, not two", () => {
  const run = feedAll(createRun("r"), [
    shopStart(),
    step("build", "build", "b1", 1, { model: ASTRA }),
    stepDone("build", "build", "b1", 1, "pass"),
    step("tests", "check", "b1", 1),
    stepDone("tests", "check", "b1", 1, "fail"),
    step("build", "build", "b1", 2, { model: ASTRA }),
    event("run", "run_resumed", { pid: 2 }),
    step("build", "build", "b1", 2, { model: ASTRA }),
  ]);
  const [a] = graphOf(run, true).columns[2];
  assert.deepEqual([a.round, a.phase], [2, "building"]);
});

test("an answer with no repository is one stretch of work, and says whether it was verified", () => {
  const spec = {
    nodes: [
      { id: "solve", kind: "agent", model: SONNET, instructions: "Work it out by running code. Be exact." },
      { id: "second", kind: "verify", model: ASTRA },
      { id: "number", kind: "verify", command: "python check.py" },
      { id: "deliver", kind: "deliver" },
    ],
    edges: [
      { from: "solve", to: "second", when: "always" },
      { from: "second", to: "number", when: "pass" },
      { from: "second", to: "solve", when: "fail", max: 2 },
      { from: "number", to: "deliver", when: "pass" },
    ],
  };
  const start = event("run", "run_started", { mode: "flow", task: "A pendulum…", repo: null, spec, lanes: [], bounds: { "second>solve:fail": 2 } });
  const run = feedAll(createRun("r"), [start]);
  let graph = graphOf(run, true);
  assert.deepEqual(graph.columns.map((column) => column.map((node) => node.id)), [["you"], ["work"], ["answer"]]);
  const work = graph.columns[1][0];
  assert.equal(work.alone, true);
  assert.deepEqual(work.members.map((member) => member.id), ["work.solve", "work.second", "work.tests"]);
  assert.equal(work.members[0].part, "solve · Work it out by running code"); // its name and its instructions, in a line
  feedAll(run, [
    step("solve", "agent", "", 1, { model: SONNET }),
    started("solve-1", SONNET, inStep("solve", "", 1)),
    finished("solve-1", "The ratio is \\(\\frac{T}{T_0} \\approx 1.180341\\).\nFINAL ANSWER: 1.180341"),
    stepDone("solve", "agent", "", 1, "pass"),
    event("run", "run_finished", { ok: false, stopped: false, state: "unverified", reason: "finished, but second, number never ran", final: "1.180341", gates: { second: "not run", number: "not run" } }),
  ]);
  graph = graphOf(run, false);
  const answer = graph.columns[2][0];
  assert.deepEqual([answer.state, answer.verified, answer.text], ["done", false, "1.180341"]);
  assert.equal(answer.stamp, "finished, but second, number never ran");
  assert.deepEqual(answer.checks.map((check) => check.status), ["FAIL", "FAIL"]);
  assert.match(graph.columns[1][0].members[0].said, /T\/T₀ ≈ 1\.180341/); // maths, not markup
  assert.equal(graph.state, "unverified");
});

test("a worker's tile says what its lead gave it to do, not that it takes a part", () => {
  const tree = [
    { id: "lead", role: "lead", layer: 0, parent: null, provider: "claude", model: "sonnet" },
    { id: "lead:plan", role: "plan", layer: 0, parent: "lead", provider: "claude", model: "sonnet" },
    { id: "lead.1", role: "worker", layer: 1, parent: "lead", provider: "claude", model: "sonnet" },
    { id: "lead.2", role: "worker", layer: 1, parent: "lead", provider: "codex", model: "gpt-6.3-astra" },
  ];
  const run = feedAll(createRun("r"), [event("run", "run_started", { mode: "swarm", question: "A pendulum", layers: [1, 2], tree })]);
  const parts = () => graphOf(run, true).seats.filter((seat) => seat.role === "works").map((seat) => seat.part);
  assert.deepEqual(parts(), ["takes one part", "takes one part"]); // nobody has been given anything yet
  feedAll(run, [
    started("lead:plan", SONNET, { parent: "lead" }),
    finished("lead:plan", '{"subtasks": ["Context: a pendulum at 90 degrees. Your task is to derive the period from energy conservation.", "Context: the same pendulum. Your task: integrate the equation numerically with two methods."]}'),
  ]);
  assert.deepEqual(parts(), ["Derive the period from energy conservation", "Integrate the equation numerically with two methods"]);
  feedAll(run, [started("lead.1", SONNET, { parent: "lead", task: "Overall question, for context only:\nA pendulum\n\nYour task:\nContext: a pendulum at 90 degrees. Your task is to derive the period from energy conservation." })]);
  assert.equal(parts()[0], "Derive the period from energy conservation");
  assert.equal(jobLine("Write a.txt holding A"), "Write a.txt holding A");
  assert.equal(plainMaths("\\[\\boxed{\\frac{T}{T_0}=1.18}\\]").trim(), "T/T₀=1.18");
});

test("work shared out into parts: each take has its part's name, and one that depends on another says so", () => {
  const spec = {
    nodes: [
      { id: "plan", kind: "plan", model: SONNET },
      { id: "build", kind: "build", model: ASTRA, takes: 3, split: true },
      { id: "merge", kind: "merge" },
      { id: "contract", kind: "check", command: "python -m unittest" },
      { id: "deliver", kind: "deliver" },
    ],
    edges: [
      { from: "plan", to: "build", when: "always" },
      { from: "build", to: "merge", when: "always" },
      { from: "merge", to: "contract", when: "always" },
      { from: "contract", to: "deliver", when: "pass" },
    ],
  };
  const shared = [
    { lane: "b1", part: "schema", needs: [], files: ["schema.py"] },
    { lane: "b2", part: "client", needs: ["b1"], files: ["client.py"] },
    { lane: "b3", part: "notes", needs: [], files: ["notes.txt"] },
  ];
  const run = feedAll(createRun("r"), [
    event("run", "run_started", { mode: "flow", task: "Agree on v2", repo: "/tmp/c", branch: "team/r", spec, lanes: ["b1", "b2", "b3"] }),
    event("run", "note", { message: "The work was shared out: schema; client (after schema); notes", shared }),
    step("build", "build", "b1", 1, { model: ASTRA, job: "Set schema.py to version 2." }),
    step("build", "build", "b3", 1, { model: ASTRA, job: "Write an unrelated note." }),
  ]);
  const graph = graphOf(run, true);
  const takes = graph.columns.find((column) => column.some((node) => node.id === "b1"));
  assert.deepEqual(takes.map((take) => [take.title, take.phase, take.needs]), [["schema", "building", []], ["client", "waiting", ["schema"]], ["notes", "building", []]]);
  assert.deepEqual(takes[1].members[0].now, ["Waits for schema to be accepted"]);
  assert.equal(takes[0].members[0].part, "Set schema.py to version 2."); // its own job, from its part
  assert.deepEqual(graph.columns.map((column) => column[0].id), ["you", "t.plan", "b1", "m", "result"]); // then the merged work and its check
});

test("a workflow swarm shows nested teams and their actual assignments on a later visit", () => {
  const spec = { nodes: [{ kind: "swarm", id: "team", model: SONNET, workers: [ASTRA, SONNET], layers: [1, 2, 3] }], edges: [] };
  const run = feedAll(createRun("r"), [
    event("run", "run_started", { mode: "flow", task: "Compare approaches", spec }),
    event("run", "step_started", { step: "team", visit: 2 }),
    started("team-2.1:plan", ASTRA), finished("team-2.1:plan", '{"subtasks":["Collect examples","Check each answer"]}'),
    started("team-2.1.2", SONNET),
  ]);
  const graph = graphOf(run, true);
  assert.equal(graph.seats.length, 6);
  const placed = layout(graph);
  assert.equal(placed.byId.get("team-2.1.1").node.model, ASTRA);
  assert.equal(placed.byId.get("team-2.2.1").node.model, ASTRA);
  const worker = placed.byId.get("team-2.1.2");
  assert.equal(worker.parent, "team:team-2.1");
  assert.equal(worker.node.model, SONNET);
  assert.equal(worker.node.part, "Check each answer");
  assert.equal(worker.node.state, "working");
  assert.deepEqual(worker.node.runs, ["team-2.1.2"]);
  assert.ok(!layout(graph, { folded: new Set([worker.parent]) }).byId.has(worker.id));
});

test("workflow mail distinguishes sent, received and answered on the reviewer when builder already finished", () => {
  const spec = {
    nodes: [
      { id: "build", kind: "build", model: ASTRA },
      { id: "tests", kind: "check", command: "pytest" },
      { id: "review", kind: "review", model: SONNET },
      { id: "deliver", kind: "deliver" },
    ],
    edges: [
      { from: "build", to: "tests", when: "always" },
      { from: "tests", to: "review", when: "pass" },
      { from: "review", to: "deliver", when: "approved" },
    ],
  };
  const said = [{ id: "n9", kind: "note", to: "b1", value: "Did you check negative inputs?", time: at() }];
  const evs = [
    event("run", "run_started", { mode: "flow", task: "Add parser", repo: "/tmp/p", branch: "team/r", spec, lanes: ["b1"] }),
    step("build", "build", "b1", 1, { model: ASTRA }),
    started("b1.build-1", ASTRA, { step: "build", lane: "b1", visit: 1 }),
    finished("b1.build-1", "Done."),
    stepDone("build", "build", "b1", 1, "pass", "1 file(s) changed"),
    step("tests", "check", "b1", 1),
  ];

  // 1. Sent while `tests` is running after `build` finished -> state is "sent" and routed to waiting reviewer.
  let graph = graphOf(feedAll(createRun("r"), evs), true, said);
  let all = nodes(graph);
  assert.equal(all.get("b1.review").notes[0].state, "sent");
  assert.equal(all.get("b1.build").notes.length, 0);

  // 2. Reviewer starts and emits `received`.
  evs.push(
    check("b1.tests", "PASS", 1),
    stepDone("tests", "check", "b1", 1, "pass", "1 passed"),
    event("run", "note", { re: "n9", seat: "b1", state: "received", what: "note", step: "review", visit: 1, by: SONNET, message: "Did you check negative inputs?" }),
    step("review", "review", "b1", 1, { model: SONNET }),
    started("b1.review-1", SONNET, { step: "review", lane: "b1", visit: 1 }),
  );
  graph = graphOf(feedAll(createRun("r"), evs), true, said);
  all = nodes(graph);
  assert.equal(all.get("b1.review").notes[0].state, "received");
  assert.equal(all.get("b1.review").notes[0].responder, "Claude Sonnet");
  assert.equal(all.get("b1.build").notes.length, 0);

  // 3. Reviewer finishes and emits `answered` with readable reply, inline evidence, and secondary raw JSON.
  const rawJson = JSON.stringify({ approved: true, findings: [], reply: "Yes, negative values raise ValueError." }, null, 2);
  evs.push(
    finished("b1.review-1", rawJson),
    event("run", "note", {
      re: "n9",
      seat: "b1",
      state: "answered",
      what: "note",
      step: "review",
      visit: 1,
      by: SONNET,
      outcome: "pass",
      revision: "abc123def456",
      evidence: { step: "review", visit: 1, outcome: "pass", revision: "abc123def456" },
      raw: rawJson,
      message: "Yes, negative values raise ValueError.",
    }),
    stepDone("review", "review", "b1", 1, "pass", "approved"),
  );
  graph = graphOf(feedAll(createRun("r"), evs), true, said);
  all = nodes(graph);
  const answered = all.get("b1.review").notes[0];
  assert.equal(answered.state, "answered");
  assert.equal(answered.responder, "Claude Sonnet");
  assert.equal(answered.reply, "Yes, negative values raise ValueError.");
  assert.equal(answered.evidence.revision, "abc123def456");
  assert.match(answered.raw, /"approved": true/);
});

test("primaryRejectionFinding skips leading positive acknowledgement and independent swarm folds challenges", () => {
  assert.equal(
    primaryRejectionFinding([
      "The arithmetic in all three parts is correct.",
      "Workers did not exchange frozen reports before reconciling.",
      "Output was too long.",
    ]),
    "Workers did not exchange frozen reports before reconciling.",
  );

  const spec = {
    nodes: [{ kind: "swarm", id: "research", protocol: "independent", model: SONNET, workers: [ASTRA, SONNET, ASTRA], layers: [1, 3] }],
    edges: [],
  };
  const run = feedAll(createRun("r"), [
    event("run", "run_started", { mode: "flow", task: "Did it save human time?", spec }),
    event("run", "step_started", { step: "research", visit: 1 }),
    started("research-1.1", ASTRA),
    finished("research-1.1", "First report 1"),
    started("research-1.1:challenge", ASTRA),
    finished("research-1.1:challenge", "Peer challenge 1"),
  ]);
  const graph = graphOf(run, true);
  const w1 = graph.seats.find((s) => s.id === "research-1.1");
  assert.equal(w1.calls, 2);
  assert.equal(w1.part, "first report + peer challenge");
  const tr = transcript(run, w1);
  assert.ok(tr.some((item) => item.kind === "start" && item.label === "Peer challenge"));
});
