// An unfinished workflow is allowed to be disconnected or have incomplete steps. Draw those
// too. Only the server's validation of this exact draft can give us a request to start.
import { person, plural } from "./people.mjs";
import { ICON, avatar, esc } from "./view.mjs";

export const KINDS = {
  plan: "Plan the work",
  agent: "Do a task or answer",
  swarm: "Ask a lead and workers",
  build: "Build in a checkout",
  check: "Run a project test",
  review: "Review a change",
  verify: "Judge an answer",
  merge: "Join the takes",
  deliver: "Deliver the result",
  summary: "Write a summary",
};
const gate = (step) => ["check", "verify", "review"].includes(step.kind);
const callsAgent = (step) => !["merge", "deliver", "check"].includes(step.kind) && !("command" in step);
const pass = (step) => gate(step) ? "pass" : "always";
const provider = (model) => String(model || "").split(":")[0];
const failure = (edge) => ["refused", "fail"].includes(edge.when);

export function addStep(spec, kind, model, after = "") {
  const { nodes, edges } = spec;
  let id = kind;
  let i = 1;
  while (nodes.some((node) => node.id === id)) id = kind + ++i;
  const step = { id, kind };
  if (callsAgent(step)) step.model = model;
  if (kind === "check") step.command = "";
  if (kind === "swarm") step.workers = [model, model];
  // Insert on the first success path only. Existing failure routes and bounds stay intact.
  const prev = nodes.find((node) => node.id === after) || nodes.at(-1);
  if (prev) {
    const onward = edges.find((edge) => edge.from === prev.id && !failure(edge));
    if (onward) {
      edges.push({ from: id, to: onward.to, when: pass(step) });
      onward.to = id;
    } else edges.push({ from: prev.id, to: id, when: pass(prev) });
  }
  nodes.splice(prev ? nodes.indexOf(prev) + 1 : 0, 0, step);
  return step;
}

export function removeStep(spec, id) {
  // Don't silently bypass a gate by joining its neighbours.
  spec.nodes = spec.nodes.filter((node) => node.id !== id);
  spec.edges = spec.edges.filter((edge) => edge.from !== id && edge.to !== id);
  if (spec.layout) {
    delete spec.layout[id];
    if (!Object.keys(spec.layout).length) delete spec.layout;
  }
}

export function renameStep(spec, step, id) {
  if (!/^[a-z][a-z0-9_-]{0,31}$/.test(id) || spec.nodes.some((other) => other !== step && other.id === id)) {
    throw new Error("Give the step a unique name of up to 32 lower-case letters, digits, - or _. Start with a letter.");
  }
  const previous = step.id;
  for (const edge of spec.edges) {
    if (edge.from === previous) edge.from = id;
    if (edge.to === previous) edge.to = id;
  }
  if (spec.layout && Object.hasOwn(spec.layout, previous)) {
    spec.layout[id] = spec.layout[previous];
    delete spec.layout[previous];
  }
  step.id = id;
}

export function connect(spec, step, target) {
  if (!step || !target || step.id === target) return null;
  const outcomes = gate(step) ? ["pass", "fail"] : ["always"];
  const when = outcomes.find((word) => !spec.edges.some((edge) => edge.from === step.id && failure(edge) === (word === "fail"))) || outcomes[0];
  const existing = spec.edges.find((edge) => edge.from === step.id && edge.to === target && failure(edge) === (when === "fail"));
  if (existing) return existing;
  const edge = { from: step.id, to: target, when };
  spec.edges.push(edge);
  return edge;
}

export function moveStepPosition(spec, stepId, x, y) {
  if (!spec?.nodes?.some((node) => node.id === stepId)) return false;
  if (!Number.isFinite(x) || !Number.isFinite(y)) return false;
  spec.layout ||= {};
  spec.layout[stepId] = { x: Math.round(x * 10) / 10, y: Math.round(y * 10) / 10 };
  return true;
}

// Task and project always come from the current room. A saved template must not later start
// an old task or work in a different checkout from the one shown in the title.
export function template(spec, name) {
  const { task, repo, about, role_decisions, ...rest } = spec;
  return { ...rest, name };
}

export function pushHistory(flow, selected = "") {
  if (!flow?.spec) return;
  flow.history ||= [];
  const snap = JSON.stringify({ spec: flow.spec, selected });
  if (flow.history.at(-1) !== snap) {
    flow.history.push(snap);
    if (flow.history.length > 50) flow.history.shift();
  }
}

export function undoHistory(flow) {
  if (!flow?.history?.length) return null;
  const restored = JSON.parse(flow.history.pop());
  flow.spec = restored.spec;
  return restored;
}

export function checksOnly(spec) {
  return Boolean(spec?.nodes?.length && spec.nodes.every((node) => node.kind === "check"));
}

// Fill a missing project check or add suites to a generated plan. Preserve the
// existing repair edges and make diagnostics continue even after a failed suite.
export function includeProjectChecks(original, input) {
  const spec = structuredClone(original);
  const standalone = checksOnly(spec);
  let tail = spec.nodes.filter((n) => n.kind === "check").at(-1);
  const lines = input.trim().split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
  for (const line of lines) {
    const named = line.match(/^([a-z][a-z0-9_-]*)\s*=\s*(.*)$/);
    if (named ? !named[2] : lines.length > 1) throw new Error("Write each line as name=command.");
    if (tail.command) {
      const next = addStep(spec, "check", "", tail.id);
      if (standalone) spec.edges.push({ from: tail.id, to: next.id, when: "fail" });
      else {
        spec.check_all = true;
        const repair = spec.edges.find((edge) => edge.from === tail.id && failure(edge));
        if (repair) spec.edges.push({ ...repair, from: next.id });
      }
      tail = next;
    }
    if (named) renameStep(spec, tail, named[1]);
    tail.command = named ? named[2] : line;
  }
  return spec;
}

export function refreshProjectChecks(spec, detected) {
  const commands = spec.nodes.filter((n) => n.kind === "check").map((n) => n.command);
  if (commands.some((cmd) => !detected.some((node) => node.command === cmd))) {
    throw new Error("The project's test commands changed. Review and edit the checks or start a new plan.");
  }
  const extra = detected.filter((n) => !commands.includes(n.command));
  if (!extra.length) return spec;
  const taken = new Set(spec.nodes.map((node) => node.id));
  const lines = extra.map(({id, command}) => {
    let number = 0;
    while (taken.has(id)) id = "suite" + ++number;
    taken.add(id);
    return id + "=" + command;
  });
  return includeProjectChecks(spec, lines.join("\n"));
}

// Permission for code kept for the owner covers one run, so a copied request asks again.
export function withdrawn(task) {
  const allowed = "Owner work allowed in this run:";
  return String(task || "").split("\n").filter((line) => !line.trim().startsWith(allowed)).join("\n").trim();
}

export function flowProposal(checked, models, requireCheck = false) {
  const { spec, shape, needs_repo } = checked;
  const problems = [];
  if (checked.budget_issue) problems.push(checked.budget_issue);
  for (const conflict of checked.conflicts || []) {
    problems.push(`Conflicting instruction in ${conflict.source}: "${conflict.text}". Remove or edit it before starting.`);
  }
  for (const item of checked.ambiguous_roles || []) {
    problems.push(`Saved instruction in ${item.source} requires confirmation: retain as role guidance, edit, or remove.`);
  }
  if (needs_repo && !spec.repo) problems.push("Choose a Git project at the top left.");
  if (checked.no_branch) problems.push(checked.no_branch);
  if (requireCheck && !spec.nodes.some((node) => node.kind === "check")) problems.push("This mode requires a project check. Add a check step and connect it.");
  for (const step of spec.nodes) {
    const used = [step.model, ...(step.models || []), ...(step.workers || []), ...(step.escalate || []).map((rule) => rule.model), step.other_tool];
    const missing = used.find((model) => model && !models.includes(model));
    if (missing) problems.push(`Choose an available model for ${step.id}. ${missing} is unavailable.`);
  }
  if (!spec.task.trim()) problems.push("Say what you want done below.");
  return {
    problems,
    shape,
    calls: spec.limits.calls,
    ready: !problems.length,
    ...(checked.revision ? { revision: checked.revision } : {}),
    ...(checked.repo_head ? { repo_head: checked.repo_head } : {}),
    ...(checked.repo_branch ? { repo_branch: checked.repo_branch } : {}),
    ...(checked.checkout_id ? { checkout_id: checked.checkout_id } : {}),
    ...(checked.branch_notice ? { branch_notice: checked.branch_notice } : {}),
    ...(checked.failing_tests ? { failing_tests: checked.failing_tests } : {}),
    ...(checked.repairs_named ? { repairs_named: true } : {}),
    ...(checked.conflicts ? { conflicts: checked.conflicts } : {}),
    ...(checked.ambiguous_roles ? { ambiguous_roles: checked.ambiguous_roles } : {}),
    request: { mode: "flow", spec, text: spec.task, repo: spec.repo || "" },
  };
}

export function composerGraph(spec, shape) {
  const columns = [];
  const links = [];
  if (spec.task) {
    columns.push([{ id: "you", kind: "you", text: spec.task }]);
    if (spec.nodes.length) links.push({ from: "you", to: "step:" + spec.nodes[0].id, kind: "flow" });
  }
  for (const [i, step] of spec.nodes.entries()) {
    const id = "step:" + step.id;
    const routes = [];
    for (const edge of spec.edges.filter((one) => one.from === step.id)) {
      const fails = failure(edge);
      const grouped = spec.check_all && step.kind === "check";
      const word = grouped ? (fails ? "After checks, fail" :
        spec.nodes.some((n) => n.id === edge.to && n.kind === "check") ? "Next test" : "All pass") :
        gate(step) ? (fails ? "Fail" : "Pass") : "Next";
      const max = edge.max ?? shape?.bounds?.[`${edge.from}>${edge.to}:${fails ? "fail" : "pass"}`];
      routes.push({ fails, text: `${word} → ${edge.to}${max ? " · max " + max : ""}` });
      links.push({ from: id, to: "step:" + edge.to, kind: fails ? "fail" : "flow" });
    }
    const models = step.models?.length ? step.models : step.model ? [step.model] : [];
    const who = models.map((model) => person(model).short).join(", ");
    let detail = who || step.command || (callsAgent(step) ? "Choose a model" : KINDS[step.kind]);
    if (step.kind === "build" && step.takes > 1) detail = `${step.takes} takes · ${detail}`;
    if (step.kind === "swarm") {
      const how = step.protocol === "independent" ? `independent · ${plural(step.workers.length, "researcher")}` : step.layers?.join(" / ") || plural(step.workers.length, "worker");
      detail += ` · ${how}`;
    }
    if (step.effort) detail += " · " + step.effort;
    columns.push([{ id, kind: "step", first: !i, step, detail, routes }]);
  }
  return { mode: "flow", state: "draft", columns, links, seats: [], totals: {}, task: spec.task, positions: spec.layout || null };
}

const label = (title, el, hidden = false) => `<label class="st-wfield"${hidden ? " hidden" : ""}>${esc(title)}${el}</label>`;
const option = (value, current, text) => `<option value="${esc(value)}"${value === current ? " selected" : ""}>${esc(text)}</option>`;
const select = (name, current, choices, attrs = "") =>
  `<select name="${name}" aria-label="${name}" ${attrs}>${choices.map((item) => Array.isArray(item) ? option(item[0], current, item[1]) : option(item, current, item)).join("")}</select>`;
const input = (name, value, attrs = "") => `<input class="st-field" name="${name}" value="${esc(value)}" ${attrs}>`;
const check = (name, value, text) => `<label class="st-wtick"><input type="checkbox" name="${name}"${value ? " checked" : ""}> ${esc(text)}</label>`;
const remove = (what, index) => `<button class="st-x" data-do="remove-${what}" data-index="${index}" aria-label="Remove ${what}">${ICON.x}</button>`;

function modelList(step, key, models) {
  const pool = step[key] || [];
  return pool.map((model, i) => `<div class="st-wrow">${select(key, model, modelChoices(models, model), `data-index="${i}"`)}${remove(key, i)}</div>`).join("") +
    `<button class="st-more" data-do="add-${key}">+ Add ${key === "workers" ? "worker" : "model"}</button>`;
}

function modelChoices(models, current) {
  return models.includes(current) ? models : [[current || "", current ? current + " (unavailable)" : "Choose a model"], ...models];
}

export function inspector(spec, step, models, effortsOf) {
  const title = `<div class="st-ih">${step.model ? avatar(person(step.model), 32) : ICON.branch}<div><b>${esc(KINDS[step.kind])}</b><span>${esc(step.kind)}${step === spec.nodes[0] ? " · first step" : ""}</span></div><button class="st-x" data-do="deselect" aria-label="Close">${ICON.x}</button></div>`;
  let body = title + label("Step name", input("id", step.id, 'spellcheck="false"'));
  if (step.kind === "verify") body += label("How to verify", select("verdict", callsAgent(step) ? "model" : "command", [["model", "Model verdict"], ["command", "Command exits 0"]]));
  if ("command" in step) body += label("Command · must exit 0", `<textarea class="st-field is-code" name="command" rows="3" spellcheck="false">${esc(step.command)}</textarea>`);
  if (callsAgent(step)) {
    const choices = step.kind === "build" ? models.filter((id) => /^(codex|claude):/.test(id)) : models;
    const levels = (id) => [["", "Model default"], ...effortsOf(id).map((one) => [one.id, one.name + " · " + one.id])];
    const multi = Boolean(step.models?.length);
    body += label(multi ? "Fallback model" : step.kind === "swarm" ? "Lead" : "Model", select("model", step.model || "", modelChoices(choices, step.model)));
    body += label("Effort", select("effort", step.effort || "", levels(step.model)));
    body += label("Reusable role guidance", `<textarea class="st-field" name="role" rows="2" placeholder="How this step works across tasks">${esc(step.role)}</textarea>`);
    body += label("Role and instructions", `<textarea class="st-field" name="instructions" rows="3">${esc(step.instructions)}</textarea>`);
    if (step.instructions) {
      body += `<div class="st-prow" style="padding-top:4px;margin-bottom:4px">
        <button class="st-btn" type="button" data-do="role-retain" data-step="${esc(step.id)}">Retain as role</button>
        <button class="st-btn is-stop" type="button" data-do="role-clear" data-step="${esc(step.id)}">Remove instruction</button>
      </div>`;
    }
    if (["agent", "verify"].includes(step.kind)) body += label("File access", select("access", step.access || "read", ["none", "read", "write"]));
    if (step.kind === "build") {
      body += label("Takes", input("takes", step.takes || 1, 'type="number" min="1" max="16"'));
      body += check("split", step.split, "Share parts of a plan and merge");
      body += '<div class="st-il">Models for the takes in turn</div>' + modelList(step, "models", choices);
      if (multi) body += '<p class="st-icap">Each take uses this list, in order, instead of the fallback.</p>';
    }
    if (step.kind === "swarm") {
      body += label("Collaboration protocol", select("protocol", step.protocol || "divide", [["divide", "Divide into sub-tasks"], ["independent", "Independent reports + peer challenge"]]));
      body += '<div class="st-il">Worker models</div>' + modelList(step, "workers", models);
      body += label("Agents per layer, starting with the lead", input("layers", step.layers?.join(", "), 'placeholder="e.g. 1, 2, 2"'));
      body += check("code", step.code, "Allow Python");
    }
    if (!["swarm", "summary"].includes(step.kind)) {
      body += '<div class="st-il">Escalation</div>';
      for (const [i, rule] of (step.escalate || []).entries()) {
        const attr = `data-rule="${i}"`;
        body += `<div class="st-wrow">After ${input("after", rule.after, attr + ' type="number" min="1" max="50"')} visits${remove("rule", i)}</div>
          <div class="st-wrow">${select("model", rule.model || "", [["", "Same model"], ...choices], attr)}${select("effort", rule.effort || "", levels(rule.model || step.model), attr)}</div>`;
      }
      body += '<button class="st-more" data-do="add-rule">+ Change model or effort on a later visit</button>';
      if (spec.overnight && ["plan", "build", "review"].includes(step.kind)) {
        const others = choices.filter((id) => provider(id) !== provider(step.model) && /^(codex|claude):/.test(id));
        body += label("Other tool", select("other_tool", step.other_tool || "", [["", "None"], ...others]));
        body += `<p class="st-icap">${step.kind === "review" ? "Reviews too once both tools have written part of the change." : "Gets one try when this step makes no progress."}</p>`;
      }
    }
  }
  if (callsAgent(step) || "command" in step) body += label("Timeout in seconds", input("timeout", step.timeout, 'type="number" min="10" max="86400" placeholder="Default"'));
  const targets = spec.nodes.filter((node) => node !== step).map((node) => node.id);
  body += '<div class="st-il">Connections</div>';
  for (const [i, edge] of spec.edges.entries()) {
    if (edge.from !== step.id) continue;
    const attr = `data-edge="${i}"`;
    const when = gate(step) ? select("when", failure(edge) ? "fail" : "pass", ["pass", "fail"], attr) : "Next";
    body += `<div class="st-wrow">${when}${select("to", edge.to, targets, attr)}${input("max", edge.max, attr + ' type="number" min="1" max="50" placeholder="Max" title="Maximum traversals"')}${remove("edge", i)}</div>`;
  }
  if (targets.length) body += select("connect", "", [["", "+ Connect to…"], ...targets]);
  body += `<p class="st-icap">First available route wins. Set Max to limit it. ${spec.overnight ? "Overnight, a failure goes back for as long as repairs make progress." : "Loops use the round limit by default."}</p>`;
  return body;
}

export const LIMITS = {
  minutes: ["Minutes", 1, 100000], calls: ["Model calls", 1, 100000],
  parallel: ["At once", 1, 16], rounds: ["Rounds per loop", 1, 50],
  cycles: ["Total loop cycles", 1, 10000], retries: ["Retries", 0, 5],
  usd: ["Spend in USD", 0.000001],
};

// Overnight, fewer loop cycles than calls are a number of repairs that he set. 0 if there is none.
export function repairCap(spec, limits = spec?.limits) {
  return spec?.overnight && limits?.cycles && !(limits.cycles >= limits.calls) ? limits.cycles : 0;
}

// The limits as the form shows them: no number where the plan has none.
export function formLimits(spec, limits = spec.limits) {
  return spec.overnight && !repairCap(spec, limits) ? { ...limits, cycles: "" } : limits;
}

// Overnight no failure counts rounds. Only a loop that goes on after a pass still does.
export function countsRounds(spec, bounds) {
  return (spec.edges || []).some((edge) => !failure(edge) && edge.max == null && bounds?.[`${edge.from}>${edge.to}:pass`]);
}

export const cyclesHint = (overnight) => overnight ? "No fixed number" : "Default";

export function limitsHTML(limits, resume = false, context = "selective", diagnostics = false, overnight = false, rounds = true) {
  const inputs = Object.entries(LIMITS).map(([key, [title, min, max]]) => {
    if (diagnostics && key !== "minutes") return "";
    const none = overnight && key === "cycles" ? cyclesHint(overnight) : resume ? "Keep" : "Default";
    const hint = resume && limits && limits[key] != null && limits[key] !== "" ? `Keep (${limits[key]})` : none;
    return label(title, input(key, resume ? "" : limits[key], `type="number" min="${min}" ${max ? `max="${max}"` : 'step="any"'} placeholder="${hint}"`), key === "rounds" && !rounds);
  }).join("");
  if (diagnostics) return `<div class="st-wlimits">${inputs}</div><p class="st-icap">These checks run without model calls.</p>`;
  const records = resume ? "" : label("Shared project records", select("context", context, [
    ["selective", "Select relevant records"], ["all", "Include all shareable records"], ["none", "Off for this run"],
  ]));
  return `<div class="st-wlimits">${inputs}</div><p class="st-icap">A USD limit runs one call at a time and stops on unknown cost. The last call can exceed the limit. Amounts use API prices, separate from subscription allowances.</p>${records}`;
}

// Overnight, a builder repairs what was merged. By day that takes a planner.
function repairMerged(spec, overnight) {
  const { nodes, edges } = spec;
  const kind = (name) => nodes.filter((n) => n.kind === name);
  if (!kind("merge").length || nodes.some((n) => n.recovery)) return;
  const added = nodes.some((n) => n.id === "repair");
  if (!overnight && added) removeStep(spec, "repair");
  const [builder] = kind("build"), [first] = kind("check");
  if (!overnight || added || !builder || !first || edges.some(failure)) return;
  if (spec.named_limits?.repairs === 0) return; // he asked for none
  for (const gate of [...kind("check"), ...kind("review")]) edges.push({ from: gate.id, to: "repair", when: "fail" });
  edges.push({ from: "repair", to: first.id });
  nodes.push({ id: "repair", kind: "build", model: builder.models?.[0] || builder.model });
}

// Overnight, a step that gets nowhere hands over to the other tool once. A plan that becomes
// overnight here takes the models it already has. Only a model that plans here may plan again.
export function nameOtherTools(spec, overnight = true) {
  const steps = spec.nodes.filter((n) => ["plan", "build", "review"].includes(n.kind) && n.model);
  const own = (n) => n.models?.length ? n.models : [n.model];
  const from = (kind, not) => steps.filter((n) => n.kind === kind).flatMap(own)
    .find((m) => /^(claude|codex):/.test(m) && !not.some((o) => provider(o) === provider(m)));
  const picks = steps.map((n) => from({ build: "review", review: "build" }[n.kind] || "plan", own(n)) ||
    (n.kind === "build" && from("build", own(n))));
  steps.forEach((n, i) => {
    delete n.other_tool;
    if (overnight && picks[i]) n.other_tool = picks[i];
  });
}

// The numbers of repairs that he set after the plan was made, in a message or in an editor:
// "cycles" for the total, or a route. The plan's versions show it, from the "first" one on. A plan
// for the night has no number of its own. One for the day has, so there only a change is his.
function ownRepairs({ history = [], first = 0, spec }) {
  const numbers = ({ overnight, limits, edges = [] }) => new Map([
    ["cycles", overnight ? repairCap({ overnight, limits }) : limits?.cycles ?? 30],
    ...edges.filter(failure).map((edge) => [`${edge.from}>${edge.to}`, edge.max ?? 0]),
  ]);
  const plans = [...history.slice(first).map((snap) => JSON.parse(snap).spec), spec];
  return new Set(plans.flatMap((plan, i) => {
    const before = i && !plans[i - 1].overnight ? numbers(plans[i - 1]) : new Map();
    return [...numbers(plan)].filter(([key, most]) =>
      plan.overnight ? most : before.has(key) && before.get(key) !== most).map(([key]) => key);
  }));
}

// What the form says for the loop cycles once he ticks or clears the overnight box. The usual
// number of a day plan goes, in view. One that he named, set or just typed stays.
export function switchCycles(flow, typed, shown, overnight) {
  if (!overnight) return typed || shown;
  return flow.repairsNamed || typed !== shown || ownRepairs(flow).has("cycles") ? typed : "";
}

// Overnight a failure goes back for as long as repairs make progress. By day it needs a number.
function switchNight(flow, limits, overnight) {
  const { spec, repairsNamed } = flow;
  const own = ownRepairs(flow);
  repairMerged(spec, overnight);
  const back = (spec.edges || []).filter(failure);
  const guided = (id) => spec.nodes.some((node) => node.id === id && node.recovery);
  for (const edge of back) {
    if (!overnight) edge.max ??= edge.from === "review" && guided(edge.to) ? 1 : Math.min(limits.cycles ?? 3, 50);
    else if (!repairsNamed && !own.has(`${edge.from}>${edge.to}`)) delete edge.max;
  }
  if (!overnight && back.length) limits.cycles ??= Math.max(...back.map((edge) => edge.max));
  nameOtherTools(spec, overnight);
}

export function commitPendingLimits(flow, pending, hasBuild = false, selected = "") {
  if (!flow?.spec || !pending) return { ok: true, applied: false };
  const next = checksOnly(flow.spec) ? { ...flow.spec.limits, calls: 0 } : {};
  for (const [key, [title, min, max]] of Object.entries(LIMITS)) {
    if (checksOnly(flow.spec) && key !== "minutes") continue;
    const raw = String(pending.values?.[key] ?? "").trim();
    if (!raw) continue;
    const num = Number(raw);
    if (!Number.isFinite(num) || num < min || (max && num > max) || (key !== "usd" && !Number.isInteger(num))) {
      return {
        ok: false,
        error: `${title} must be ${key === "usd" ? "greater than 0" : `a whole number from ${min} to ${max}`}.`,
      };
    }
    next[key] = key === "usd" ? raw : num;
  }
  pushHistory(flow, selected);
  const overnight = Boolean(pending.overnight);
  if (overnight !== Boolean(flow.spec.overnight)) switchNight(flow, next, overnight);
  flow.spec.overnight = overnight;
  flow.spec.limits = next;
  if ("suggested_limits" in flow.spec || flow.spec.nodes?.some(n=>n.require_files || n.recovery))
    flow.spec.suggested_limits = false;
  flow.spec.context = pending.context || "selective";
  if (hasBuild && pending.protect !== null && pending.protect !== undefined) {
    const patterns = String(pending.protect || "").split("\n").map((line) => line.trim()).filter(Boolean);
    if (patterns.length) flow.spec.protect = patterns;
    else delete flow.spec.protect;
  }
  return { ok: true, applied: true };
}
