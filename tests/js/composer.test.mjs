// Draft editing and the exact graph sent for server validation. No agents are called here.
import assert from "node:assert/strict";
import { test } from "node:test";
import { readFileSync } from "node:fs";

import {
  addStep,
  commitPendingLimits,
  composerGraph,
  connect,
  flowProposal,
  includeProjectChecks,
  refreshProjectChecks,
  inspector,
  limitsHTML,
  moveStepPosition,
  pushHistory,
  removeStep,
  renameStep,
  template,
  undoHistory,
  withdrawn,
} from "../../src/agent_arena/stage/composer.mjs";
import { layout } from "../../src/agent_arena/stage/layout.mjs";

const engineer = () => JSON.parse(readFileSync(new URL("../../src/agent_arena/workflows/engineering.json", import.meta.url)));
const model = "claude:sonnet";

test("build a draft from scratch with a conditional return, then rename both ends", () => {
  const spec = { nodes: [], edges: [], task: "Answer the question." };
  const author = addStep(spec, "agent", model);
  const judge = addStep(spec, "verify", "codex:default");
  const delivery = addStep(spec, "deliver");
  connect(spec, judge, author.id);
  renameStep(spec, author, "solve");
  renameStep(spec, judge, "second");
  assert.deepEqual(spec.edges, [
    { from: "solve", to: "second", when: "always" },
    { from: "second", to: "deliver", when: "pass" },
    { from: "second", to: "solve", when: "fail" },
  ]);
  const graph = composerGraph(spec, { bounds: { "second>solve:fail": 3 } });
  assert.deepEqual(graph.columns.flat().map((node) => node.id), ["you", "step:solve", "step:second", "step:deliver"]);
  assert.deepEqual(graph.columns[2][0].routes.map((route) => route.text), ["Pass → deliver", "Fail → solve · max 3"]);
  assert.throws(() => renameStep(spec, delivery, "solve"), /unique/);
  assert.equal(delivery.id, "deliver");
});

test("grouped gate routes distinguish the next suite from the repair decision", () => {
  const spec = engineer();
  addStep(spec, "check", "", "tests");
  spec.check_all = true;
  const nodes = composerGraph(spec).columns.flat();
  const routes = (id) => nodes.find((n) => n.id === "step:" + id).routes.map((r) => r.text);
  assert.deepEqual(routes("tests"), ["Next test → check", "After checks, fail → build · max 3"]);
  assert.deepEqual(routes("check"), ["All pass → review"]);
});

test("several commands can fill a missing engineering check without losing the review or repair budget", () => {
  const spec = engineer();
  spec.nodes.find(n=>n.id==="tests").command = "";
  const next = includeProjectChecks(spec, "unit=python3 -m pytest -q\nweb=node --test\n");
  assert.equal(spec.nodes.length,5);
  assert.equal(next.check_all,true);
  assert.deepEqual(next.nodes.filter(n=>n.kind==="check").map(n=>[n.id,n.command]),
    [["unit","python3 -m pytest -q"],["web","node --test"]]);
  assert.deepEqual(next.edges.filter(e=>e.when==="fail").map(e=>[e.from,e.to,e.max]),
    [["unit","build",3],["web","build",3]]);
  assert.ok(next.edges.some(e=>e.from==="web"&&e.when==="pass"&&e.to==="review"));
  assert.deepEqual(next.limits,spec.limits);
  assert.throws(()=>includeProjectChecks(spec, "unit=python3 -m pytest\nweb="),/name=command/);
  assert.throws(()=>includeProjectChecks(spec, "tests=cmd1\ntests=cmd2"),/unique/);
  assert.equal(includeProjectChecks(spec,"git diff --check").nodes[2].command,"git diff --check");
});

test("extending check-only plans keeps both outcomes connected and never adds a writer", () => {
  const spec = {nodes:[{id:"tests",kind:"check",command:""}], edges:[], limits:{calls:0}};
  const first = includeProjectChecks(spec, "py=python3 -m pytest -k foo=bar\njs=node --test");
  const full = includeProjectChecks(first,"go=go test ./...");
  assert.equal(full.limits.calls,0);
  assert.ok(full.nodes.every(n=>n.kind==="check"));
  assert.equal(full.nodes[0].command,"python3 -m pytest -k foo=bar");
  assert.deepEqual(full.edges.map(e=>[e.from,e.to,e.when]), [
    ["py","js","pass"],["py","js","fail"],["js","go","pass"],["js","go","fail"]]);
  assert.equal(full.check_all,undefined);
});

test("a new base can add suites without dropping existing commands or renaming user steps", () => {
  const spec = engineer();
  const test = spec.nodes.find(n=>n.kind==="check");
  test.command = "npm test";
  const current = {id:"javascript",command:"npm test"};
  assert.equal(refreshProjectChecks(spec,[current]),spec);
  const next = refreshProjectChecks(spec,[{id:"tests",command:"python3 -m pytest -q"},current]);
  const checks = next.nodes.filter(n=>n.kind==="check");
  assert.deepEqual(checks.map(n=>n.command),["npm test","python3 -m pytest -q"]);
  assert.equal(new Set(checks.map(n=>n.id)).size,2);
  assert.equal(checks[0].id,"tests");
  assert.equal(next.check_all,true);
  assert.throws(()=>refreshProjectChecks(spec, [{id:"tests",command:"pnpm test"}]),/test commands changed/);
  assert.equal(spec.nodes.length,5);
});

test("insert a gate without changing the template's failure loops, remove it without guessing a bypass", () => {
  const spec = engineer();
  const before = spec.edges.filter((edge) => edge.max).map((edge) => ({ ...edge }));
  const extra = addStep(spec, "check", "", "tests");
  assert.equal(extra.command, "");
  assert.deepEqual(spec.edges.filter((edge) => edge.max), before);
  assert.deepEqual(spec.edges.find((edge) => edge.to === extra.id), { from: "tests", to: "check", when: "pass" });
  assert.deepEqual(spec.edges.at(-1), { from: "check", to: "review", when: "pass" });
  assert.equal(addStep(spec, "check", "", "check").id, "check2");
  removeStep(spec, "check");
  assert.ok(spec.edges.every((edge) => edge.to !== "check" && edge.from !== "check"));
  const graph = composerGraph(spec);
  assert.ok(graph.columns.flat().some((node) => node.id === "step:check2"), "disconnected steps are still editable");
  assert.ok(!graph.links.some((link) => link.from === "step:tests" && link.to === "step:check2"));
});

test("the draft graph draws all real template edges and limits across and down", () => {
  const spec = engineer();
  const graph = composerGraph(spec);
  assert.equal(graph.links.length, spec.edges.length);
  assert.deepEqual(graph.links.filter((link) => link.kind === "fail").map((link) => link.from), ["step:tests", "step:review"]);
  for (const flow of ["across", "down"]) {
    const placed = layout(graph, { flow, free: { w: 800, h: 760 } });
    assert.equal(placed.flow, flow);
    assert.equal(placed.boxes.length, spec.nodes.length);
    assert.equal(placed.strokes.length, spec.edges.length);
    for (const edge of placed.strokes) {
      assert.doesNotMatch(edge.d, /NaN|undefined/);
      assert.ok(placed.byId.has(edge.from) && placed.byId.has(edge.to));
    }
  }
});

test("saving removes the task and checkout while preserving actual checks and all limits", () => {
  const spec = { ...engineer(), repo: "/project", task: "Private task", overnight: true, protect: ["tests/*"] };
  const saved = template(spec, "my-workflow");
  assert.equal(saved.name, "my-workflow");
  assert.equal(saved.repo, undefined);
  assert.equal(saved.task, undefined);
  assert.equal(saved.about, undefined);
  assert.equal(saved.overnight, true);
  for (const key of ["nodes", "edges", "limits", "protect"]) assert.deepEqual(saved[key], spec[key]);
  assert.equal(spec.repo, "/project");
});

test("a checked structure still needs a task, required repo, project test and available models to launch", () => {
  const spec = { task: "", limits: { calls: 7 }, nodes: [{ kind: "build", id: "build", model }] };
  const checked = { spec, shape: { gates: [] }, needs_repo: true };
  const blocked = flowProposal(checked, [], true);
  assert.equal(blocked.ready, false);
  assert.equal(blocked.problems.length, 4);
  spec.repo = "/project";
  spec.task = "Build it";
  spec.nodes.push({ kind: "check", id: "check", command: "pytest" });
  const ready = flowProposal(checked, [model], true);
  assert.equal(ready.ready, true);
  const unknown = flowProposal({ ...checked, budget_issue: "Unknown cost" }, [model], true);
  assert.equal(unknown.ready, false);
  assert.deepEqual(unknown.problems, ["Unknown cost"]);
  assert.deepEqual(ready.request, { mode: "flow", spec, text: spec.task, repo: spec.repo });
  spec.nodes[0].escalate = [{ after: 2, model: "gone" }];
  assert.equal(flowProposal(checked, [model], true).ready, false);
});

test("step inspector escapes editable text, exposes only the model's efforts and preserves nested worker settings", () => {
  const step = { kind: "swarm", id: "team", workers: [model], layers: [1, 2, 3], model, instructions: "</textarea><script>", code: true };
  const html = inspector({ nodes: [step], edges: [] }, step, [model], () => [{ id: "high", name: "Deep" }]);
  assert.doesNotMatch(html, /<script>|value="ultra"/);
  assert.match(html, /value="high"/);
  assert.match(html, /name="layers" value="1, 2, 3"/);
  assert.match(html, /name="code" checked/);
  assert.match(html, /name="workers"/);
  assert.match(limitsHTML({ retries: 0, usd: "2.10" }), /name="usd" value="2.10"/);
  assert.match(limitsHTML({ calls: 13 }, true), /name="calls" value=""/);
  assert.match(limitsHTML({}), /value="selective" selected/);
  assert.match(limitsHTML({}, false, "none"), /value="none" selected/);
  assert.doesNotMatch(limitsHTML({}, true), /name="context"/);
  assert.match(limitsHTML({ calls: 12 }, true), /placeholder="Keep \(12\)"/);
});

test("flowProposal blocks conflicting or unconfirmed saved role instructions and carries revision", () => {
  const spec = { task: "Test whether the swarm interface works.", limits: { calls: 10 }, nodes: [{ kind: "agent", id: "solve", model, instructions: "Solve x-1=0" }] };
  const conflicted = flowProposal(
    { spec, shape: { gates: [] }, needs_repo: false, revision: "rev-1234", conflicts: [{ step: "solve", source: 'saved · step "solve"', text: "Solve x-1=0" }] },
    [model],
  );
  assert.equal(conflicted.ready, false);
  assert.equal(conflicted.revision, "rev-1234");
  assert.match(conflicted.problems[0], /Conflicting instruction.*Solve x-1=0/);

  const ambiguous = flowProposal(
    { spec, shape: { gates: [] }, needs_repo: false, ambiguous_roles: [{ step: "solve", source: 'saved · step "solve"', text: "Use SI units" }] },
    [model],
  );
  assert.equal(ambiguous.ready, false);
  assert.match(ambiguous.problems[0], /requires confirmation/);
});

test("undoHistory restores removed steps and all four disconnected edges", () => {
  const spec = engineer();
  const flow = { spec, history: [] };
  const edgesBefore = structuredClone(spec.edges);
  assert.equal(spec.edges.filter((e) => e.from === "tests" || e.to === "tests").length, 3);
  // Add a fourth edge incident to tests so removing tests disconnects four edges, as in the audit.
  const lint = addStep(spec, "check", "", "tests");
  const withFour = structuredClone(spec);
  pushHistory(flow, "step:tests");
  removeStep(flow.spec, "tests");
  assert.ok(!flow.spec.nodes.some((n) => n.id === "tests"));
  assert.ok(!flow.spec.edges.some((e) => e.from === "tests" || e.to === "tests"));
  const restored = undoHistory(flow);
  assert.equal(restored.selected, "step:tests");
  assert.deepEqual(flow.spec, withFour);
  assert.ok(flow.spec.nodes.some((n) => n.id === lint.id));
  assert.ok(edgesBefore.length > 0);
});

test("commitPendingLimits applies unapplied 8-hour/12-call/1-cycle/0-retry edits atomically or blocks without losing edits", () => {
  const spec = { ...engineer(), task: "Overnight build", repo: "/project", suggested_limits: true };
  const flow = { spec, history: [] };
  const originalLimits = structuredClone(spec.limits);
  const badPending = {
    values: { minutes: "480", calls: "0", cycles: "1", retries: "0" },
    context: "none",
    protect: "tests/*\ndocs/*",
    overnight: true,
    dirty: true,
  };
  const blocked = commitPendingLimits(flow, badPending, true, "step:build");
  assert.equal(blocked.ok, false);
  assert.match(blocked.error, /Model calls must be a whole number/);
  assert.deepEqual(flow.spec.limits, originalLimits, "invalid limit blocks without mutating spec");
  assert.equal(flow.spec.suggested_limits, true);
  assert.equal(badPending.values.minutes, "480", "pending user edits are preserved");

  const validPending = {
    values: { minutes: "480", calls: "12", parallel: "2", rounds: "2", cycles: "1", retries: "0", usd: "5.00" },
    context: "none",
    protect: "tests/*\ndocs/*",
    overnight: true,
    dirty: true,
  };
  const applied = commitPendingLimits(flow, validPending, true, "step:build");
  assert.equal(applied.ok, true);
  assert.equal(flow.spec.suggested_limits, false, "manual limits stay pinned during resizing");
  assert.deepEqual(flow.spec.limits, {
    minutes: 480,
    calls: 12,
    parallel: 2,
    rounds: 2,
    cycles: 1,
    retries: 0,
    usd: "5.00",
  });
  assert.equal(flow.spec.context, "none");
  assert.deepEqual(flow.spec.protect, ["tests/*", "docs/*"]);
  assert.equal(flow.spec.overnight, true);

  const saved = template(flow.spec, "overnight-eight");
  assert.deepEqual(saved.limits, flow.spec.limits);
  assert.equal(saved.context, "none");
  assert.deepEqual(saved.protect, ["tests/*", "docs/*"]);
  assert.equal(saved.overnight, true);
});

test("pointer node movement, pointer edge creation, and undo edit the exact same graph", () => {
  const spec = engineer();
  const flow = { spec, history: [] };

  // 1. Move `review` node via pointer handler and confirm layout places box & strokes at new coords.
  pushHistory(flow, "step:review");
  assert.equal(moveStepPosition(flow.spec, "review", 620, 290), true);
  const placedMoved = layout(composerGraph(flow.spec), { flow: "across", free: { w: 1000, h: 760 } });
  const reviewBox = placedMoved.byId.get("step:review");
  assert.equal(reviewBox.x, 620);
  assert.equal(reviewBox.y, 290);
  for (const stroke of placedMoved.strokes) assert.doesNotMatch(stroke.d, /NaN|undefined/);

  // 2. Remove `tests` (disconnecting its edges), then reconnect or undo to restore node + coords + edges.
  const beforeRemove = structuredClone(flow.spec);
  pushHistory(flow, "step:tests");
  removeStep(flow.spec, "tests");
  assert.ok(!flow.spec.nodes.some((n) => n.id === "tests"));

  // Pointer edge creation (`connect`) from `build` to `review` edits `spec.edges` directly without duplicates.
  const buildStep = flow.spec.nodes.find((n) => n.id === "build");
  pushHistory(flow, "step:build");
  connect(flow.spec, buildStep, "review");
  const edgeCount = flow.spec.edges.length;
  connect(flow.spec, buildStep, "review");
  assert.equal(flow.spec.edges.length, edgeCount, "duplicate drag does not add duplicate edge");

  // Undo twice restores pre-connect and then pre-remove (restoring `tests` and all disconnected edges).
  undoHistory(flow);
  undoHistory(flow);
  assert.deepEqual(flow.spec, beforeRemove);
});

test("a copied request asks again for code kept for the owner", () => {
  const allowed = 'Finish it.\n\nOwner work allowed in this run: ["core.py::value"]';
  assert.equal(withdrawn(allowed), "Finish it.");
  assert.equal(withdrawn("Finish it.\n\nKeep the names."), "Finish it.\n\nKeep the names.");
  assert.equal(withdrawn(undefined), "");
  const words = readFileSync(new URL("../../src/agent_arena/owner.py", import.meta.url), "utf8");
  assert.ok(words.includes('ALLOWED = "Owner work allowed in this run:"'), "the page and the engine use the same line");
});
