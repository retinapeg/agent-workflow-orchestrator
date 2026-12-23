// From a run's event log to what the stage draws.
//
// `feed` folds the engine's events (see events.py) into a run: every agent the engine started,
// what each one did, the checks and how the run ended. `graphOf` turns that run into the graph:
// seats (one tile for each part someone plays, however many rounds it takes them), the things
// they make, the groups they work in and the loops between them. A workflow that has not started
// is the same graph with nobody at work yet: `draftRun` builds it from a proposal.
//
// Pure: no page, no network, no clock. The tests run this file under Node.

import { activity, effortName, lastLine, person, plainMaths } from "./people.mjs";
import { recordAgentEvent } from "./agent-log.mjs";

const MAX_TEXT = 400_000;
const MAX_PARTS = 600;

// ---------------------------------------------------------------- folding the log

// Mirror context.measure. A step can make several calls. This counts the context
// prepared for each step once, regardless of retries, caching or later tool lookups.
export function contextUsage(steps) {
  const seen = new Set();
  let chars = 0, repeated = 0;
  const deliveries = [];
  for (const { step, visit, lane, context } of steps) {
    if (!context) continue;
    chars += count(context.chars);
    for (const [id, size] of Object.entries(context.sizes || {})) {
      if (seen.has(id)) repeated += count(size);
      seen.add(id);
    }
    deliveries.push({ step, visit, lane, ids: Array.isArray(context.ids) ? context.ids : [], of: count(context.of) });
  }
  return { chars, repeated, deliveries };
}

export function createRun(name = "") {
  return {
    name,
    mode: "",
    meta: null, // the run_started event
    implementation: null, // most recent start or resume, independent of the current window
    end: null, // the run_finished event
    waits: new Map(), // for a tool that takes no calls, or for the charger (""): {for, until, message}
    busy: new Set(), // agents at work in a step, and steps that need no agent
    // What the whole run waits for. Nothing for as long as one of its steps works. He can end the
    // wait for the charger himself. Of the tools, the next try counts.
    get waiting() {
      if (this.busy.size || !this.waits.size) return null;
      return this.waits.get("") || [...this.waits.values()].reduce((a, b) => (b.until < a.until ? b : a));
    },
    agents: new Map(), // the engine's agent id -> what that agent did
    logs: new Map(), // agent-specific views of the same durable log
    steps: [], // a workflow's steps as they were visited: {step, type, lane, visit, outcome, ...}
    shared: [], // work shared out into parts: {lane, part, needs, files} for each take
    checks: [],
    boundaries: [], // interruptions, pauses and resumption points in log order
    notes: [],
    receipts: new Map(), // "entry id|seat" -> what that seat did with something left for it

    seq: 0,
    lastTime: null,
  };
}

function blankAgent(id) {
  return {
    id,
    provider: "",
    model: "",
    effort: "",
    parent: null,
    step: "",
    lane: "",
    task: "",
    system: "",
    started: null,
    finished: null,
    ok: null,
    error: null,
    text: "",
    parts: [], // in the order they happened: {kind: "text" | "tool" | "code" | "error", ...}
    calls: 0,
    cost: 0,
    priced: true, // false once one of its answers came back without a cost
    estimated: false,
    seconds: 0,
    read: 0,
    wrote: 0,
  };
}

function push(agent, part) {
  agent.parts.push(part);
  if (agent.parts.length > MAX_PARTS) agent.parts.splice(0, agent.parts.length - MAX_PARTS);
}

function count(value) {
  return Number.isFinite(value) ? value : 0;
}

export function feed(run, event) {
  if (!event || typeof event !== "object") return run;
  run.seq = Math.max(run.seq, count(event.seq));
  run.lastTime = event.time || run.lastTime;
  const kind = event.kind;
  if (!run.meta?.spec?.research) recordAgentEvent(run.logs, event);
  if (event.agent === "run") {
    if (kind === "run_resumed" || kind === "run_finished") {
      run.waits.clear();
      run.busy.clear();
    }
    if (kind === "run_started") {
      run.meta = event;
      run.implementation = event.implementation || null;
      run.mode = event.mode || run.mode;
    } else if (kind === "run_resumed") {
      if (run.end) run.boundaries.push(run.end);
      run.boundaries.push(event);
      run.end = null; // carried on from its checkpoint: it has not ended after all
      run.implementation = event.implementation || null;
      if (event.limits && run.meta?.spec) run.meta = { ...run.meta, spec: { ...run.meta.spec, limits: event.limits } };
      // A step the earlier process never finished was cut short; it is visited again.
      for (const step of run.steps) if (!step.finished) Object.assign(step, { finished: event.time, endSeq: event.seq, outcome: "stopped", detail: "cut short" });
    } else if (kind === "step_started") {
      if (!event.model) run.busy.add(` ${event.lane || ""}`); // tests, a merge or the delivery
      run.steps.push({
        seq: event.seq,
        revision: event.revision || "",
        step: String(event.step || ""),
        type: String(event.type || ""),
        lane: String(event.lane || ""),
        visit: count(event.visit) || 1,
        model: String(event.model || ""),
        effort: String(event.effort || ""),
        job: String(event.job || ""),
        context: event.context || null,
        started: event.time,
        finished: null,
        outcome: "",
        detail: "",
      });
    } else if (kind === "step_finished") {
      run.busy.delete(` ${event.lane || ""}`);
      const open = [...run.steps].reverse().find((step) => !step.finished && step.step === event.step && step.lane === String(event.lane || ""));
      if (open) Object.assign(open, {
        finished: event.time, endSeq: event.seq, outcome: String(event.outcome || ""), detail: String(event.detail || ""),
        revision: event.revision || open.revision, seconds: event.seconds,
      });
    } else if (kind === "run_finished") {
      run.end = event;
    } else if (kind === "check") {
      run.checks.push({
        seq: event.seq,
        command: event.command || "",
        feedback: event.feedback || "",
        passedTests: event.passed_tests,
        repairBlocked: String(event.repair_blocked || ""),
        environment: event.environment,
        sandboxed: event.sandboxed === true,
        comparison: String(event.comparison || ""),
        baseline: event.baseline,
        existingFailures: event.existing,
        newFailures: event.new,
        changedFailures: event.changed,
        clearedFailures: event.cleared,
        lostFailures: event.lost,
        localConnections: event.test_loopback,
        step: event.step || "",
        lane: event.lane || "",
        visit: event.visit,
        name: String(event.name || ""),
        status: String(event.status || ""),
        detail: String(event.detail || ""),
        round: event.round ?? null,
        revision: event.revision || "",
        time: event.time,
      });
    } else if (kind === "note" && event.re) {
      // The run's answer to something left in its inbox: received, answered, read, applied, refused or missed.
      // Older builds copied the step summary to every note. Only a dedicated
      // reply is an answer. The step itself already carries the builder's output.
      const summary = event.state === "answered" && !(event.raw && jsonIn(event.raw)?.reply);
      const by = String(event.by || "");
      run.receipts.set(`${event.re}|${event.seat || ""}`, {
        seq: event.seq,
        state: summary ? "received" : String(event.state || ""),
        seat: String(event.seat || ""),
        what: String(event.what || ""),
        round: event.round ?? null,
        step: String(event.step || ""),
        visit: event.visit ?? null,
        by: by.startsWith("codex:") ? "codex" : by, // A receipt only knows the assigned model.
        outcome: String(event.outcome || ""),
        revision: String(event.revision || ""),
        evidence: event.evidence && typeof event.evidence === "object" ? event.evidence : null,
        raw: String(event.raw || ""),
        time: event.time,
        message: summary ? "" : String(event.message || ""),
      });
    } else if (kind === "note" || kind === "error") {
      if (event.what === "waiting") run.waits.set(event.provider || "", { for: event.warning === "power" ? "power" : "tool", until: event.until || "", message: String(event.message || "") });
      if (event.what === "waited") run.waits.delete(event.provider || "");
      if (Array.isArray(event.shared)) run.shared = event.shared; // who has which part, and who waits for whom
      // Older workers rendered an empty path list as a change. Trust the recorded paths.
      const empty = event.what === "scope" && Array.isArray(event.paths) && !event.paths.length;
      run.notes.push({ ...event, message: empty ? "No files changed" : String(event.message || event.error || "") });
    }
    return run;
  }
  const id = String(event.agent);
  let agent = run.agents.get(id);
  if (!agent) {
    agent = blankAgent(id);
    run.agents.set(id, agent);
  }
  const call = `${id} ${event.dispatch ?? ""}`;
  if (kind === "agent_started") {
    if (event.step) run.busy.add(call); // the small call that asks whether a wait is over has none
    // The same agent can be started again (a swarm worker after its code has run): its earlier
    // work stays in `parts`, and it counts as working once more.
    if (agent.started) push(agent, { kind: "again", time: event.time });
    Object.assign(agent, {
      seq: event.seq,
      visit: event.visit,
      provider: event.provider || "",
      model: event.model || "",
      reportedModel: "",
      effort: event.effort || "",
      parent: event.parent ?? null,
      task: agent.task || String(event.task || ""),
      // In a workflow, everything an agent does says which step, take and visit it is part of.
      step: String(event.step || agent.step || ""),
      participant: event.participant,
      turn: event.turn,
      lane: String(event.lane || agent.lane || ""),
      system: String(event.system || ""),
      started: agent.started || event.time,
      finished: null,
      ok: null,
      error: null,
      text: "",
      review: null,
    });
    // Resume can reuse this agent id and replace its seq. Keep evidence on the original step.
    const open = run.steps.findLast((s) => !s.finished && s.step === agent.step && s.lane === agent.lane);
    if (open) open.agentStarted = true;
  } else if (kind === "review") {
    agent.review = event;
  } else if (kind === "text") {
    const text = String(event.text || "");
    if (agent.text.length < MAX_TEXT) agent.text += text;
    const last = agent.parts[agent.parts.length - 1];
    if (last && last.kind === "text") {
      if (last.text.length < MAX_TEXT) last.text += text;
      last.time = event.time;
    } else {
      push(agent, { kind: "text", text, time: event.time });
    }
  } else if (kind === "tool") {
    push(agent, { kind: "tool", name: event.name, detail: event.detail, time: event.time });
  } else if (kind === "code") {
    push(agent, {
      kind: "code",
      code: String(event.code || ""),
      output: String(event.output || ""),
      exit: event.exit_code,
      time: event.time,
    });
  } else if (kind === "error" || kind === "note") {
    push(agent, {
      kind,
      text: String(event.message || event.error || event.detail || ""),
      time: event.time,
      note: event,
    });
  } else if (kind === "agent_finished") {
    run.busy.delete(call);
    agent.finished = event.time;
    agent.canContinue = Boolean(event.session);
    agent.ok = Boolean(event.ok);
    agent.error = event.error || null;
    if (typeof event.text === "string" && event.text) agent.text = event.text.slice(0, MAX_TEXT);
    const calls = Array.isArray(event.calls) ? event.calls : [];
    if (agent.participant) {
      agent.tokenCounts = calls.length > 0 && calls.every((c) =>
        Number.isFinite(c.input) && Number.isFinite(c.output));
      agent.turnCost = event.cost_usd;
    }
    if (calls.length && calls.every((call) =>
      call.model_source === "reported" && call.model && call.model === calls[0].model)) {
      agent.reportedModel = calls[0].model;
    }
    agent.calls += calls.length;
    if (!calls.length && event.ok === false && event.cost_usd == null) {
      agent.missingUsage = true;
      agent.priced = false;
    }
    if (calls.length) {
      const field = event.cost_usd;
      const amount = typeof field === "number" || (typeof field === "string" && field.trim()) ?
        Number(field) : NaN;
      if (Number.isFinite(amount) && amount >= 0) agent.cost += amount;
      else agent.priced = false;
    }
    agent.estimated = agent.estimated || event.cost_source === "table";
    agent.seconds += count(event.duration_seconds);
    for (const call of calls) {
      const cached = call.input_includes_cache_read
        ? 0
        : count(call.cache_read) + count(call.cache_write);
      agent.read += count(call.input) + cached;
      agent.wrote += count(call.output);
    }
  }
  return run;
}

export function feedAll(run, events) {
  for (const event of events) feed(run, event);
  return run;
}

// ---------------------------------------------------------------- small helpers

const LETTERS = "ABCDEFGHIJKLMNOP";

function spell(model) {
  return Array.isArray(model) ? model.filter(Boolean).join(":") : String(model || "");
}

function modelOf(agent) {
  return agent.model ? `${agent.provider}:${agent.model}` : agent.provider;
}

// What an agent is doing right now, newest last, at most three lines.
export function nowLines(agent) {
  if (!agent || agent.finished) return [];
  const lines = [];
  for (const part of agent.parts.slice(-6)) {
    let line = "";
    if (part.kind === "tool") line = activity(part.name, part.detail);
    else if (part.kind === "code") line = "Running Python";
    else if (part.kind === "text") line = lastLine(part.text);
    else if (part.kind === "error") line = part.text;
    if (line && lines[lines.length - 1] !== line) lines.push(line);
  }
  return lines.slice(-3);
}

// Why a run ended, in the engine's own wording when it recorded one.
function endedBy(end) {
  return end.stop ? `${end.stop.what} ${end.stop.where} ${end.stop.next}` : String(end.reason || "");
}

function firstWords(text, limit = 220) {
  const clean = plainMaths(String(text || "").replace(/```[\s\S]*?```/g, " "))
    .replace(/[#*`>]/g, "")
    .replace(/\s+/g, " ")
    .trim();
  return clean.length > limit ? `${clean.slice(0, limit - 1)}…` : clean;
}

// One line saying what a piece of work is: its first sentence, cut to fit a tile.
export function jobLine(text, limit = 96) {
  let clean = plainMaths(String(text || ""))
    .replace(/[#*`>]/g, "")
    .replace(/\s+/g, " ")
    .trim();
  // A lead often sets the scene first. What the job is comes after "Your task".
  const said = clean.match(/\b(?:your (?:task|job|part)|task|goal)\b\s*(?:is|:)\s*(?:to\s+)?/i);
  if (said) clean = clean.slice(said.index + said[0].length);
  else clean = clean.replace(/^context:\s*/i, "");
  clean = clean.charAt(0).toUpperCase() + clean.slice(1);
  const sentence = clean.match(/^.{12,}?[.!?](?=\s|$)/);
  const line = sentence && sentence[0].length <= limit ? sentence[0].replace(/[.]$/, "") : clean;
  return line.length > limit ? `${line.slice(0, limit - 1)}…` : line;
}

// What a team member was given to do: the part its lead wrote for it. From its own task once
// it has started, from the lead's plan before that.
function partGiven(run, id, parent, index) {
  const own = run.agents.get(id);
  const marker = "Your task:\n";
  const at = own ? own.task.lastIndexOf(marker) : -1;
  if (at >= 0) return jobLine(own.task.slice(at + marker.length));
  const planning = run.agents.get(`${parent}:plan`);
  const plan = planning && planning.finished ? jsonIn(planning.text) : null;
  const part = plan && Array.isArray(plan.subtasks) ? plan.subtasks[index] : "";
  return typeof part === "string" ? jobLine(part) : "";
}

const POSITIVE_FINDING = /\b(correct|accurate|right|valid|sound|clean|good|well[- ]structured|passes|passed|matches|verified|confirmed|succeeded|clear|complete)\b/i;
const DEFECT_FINDING = /\b(not|no|never|neither|nor|missing|lacks?|lacking|failed|fails?|failure|wrong|error|errors|bug|bugs|leak|leaks|leaked|exceed\w*|excessive|without|instead|unmet|incomplete|must|should|needs?|required?|requires|omit\w*|absent|broken|incorrect|inaccurate|invalid|unsound|unclear|mismatch\w*|conflict\w*|cannot|can't|didn't|doesn't|isn't|aren't|wasn't|weren't|won't|stale|unverified|untested|however|but|yet|although|though|except|only)\b/i;

export function primaryRejectionFinding(findings) {
  const cleaned = (Array.isArray(findings) ? findings : []).map((item) => String(item || "").trim()).filter(Boolean);
  if (!cleaned.length) return "";
  if (cleaned.length === 1) return cleaned[0];
  for (const item of cleaned) {
    if (DEFECT_FINDING.test(item) || !POSITIVE_FINDING.test(item)) return item;
  }
  return cleaned[0];
}

// The first JSON object in a model's reply, however it was wrapped. Null if there is none.
export function jsonIn(text) {
  const source = String(text || "");
  const start = source.indexOf("{");
  const stop = source.lastIndexOf("}");
  if (start < 0 || stop <= start) return null;
  try {
    const value = JSON.parse(source.slice(start, stop + 1));
    return value && typeof value === "object" && !Array.isArray(value) ? value : null;
  } catch {
    return null;
  }
}

function sum(agents) {
  const total = { calls: 0, cost: 0, priced: true, estimated: false, seconds: 0, read: 0, wrote: 0 };
  for (const agent of agents) {
    total.calls += agent.calls;
    total.seconds += agent.seconds;
    total.read += agent.read;
    total.wrote += agent.wrote;
    if (!agent.priced) total.priced = false;
    if (agent.calls) {
      total.cost += agent.cost;
      total.estimated = total.estimated || agent.estimated;
    }
  }
  return total;
}

function seat(id, model, role, part, agents, extra = {}) {
  const latest = agents[agents.length - 1] || null;
  const used = sum(agents);
  return {
    id,
    kind: "seat",
    model,
    who: person(model),
    role,
    part,
    state: "planned",
    now: nowLines(latest),
    said: latest && latest.finished ? firstWords(latest.text) : "",
    runs: agents.map((agent) => agent.id),
    error: latest && latest.error && latest.error !== "stopped" ? String(latest.error) : "",
    live: Boolean(latest && latest.started && !latest.finished),
    effort: latest ? latest.effort : "",
    notes: [],
    ...used,
    ...extra,
  };
}

// What has been said to one seat, with what became of each thing: a note is delivered/sent until
// the run answers for it (received -> answered, read, or missed); a setting waits until applied.
function saidTo(run, said, key, live, isFlow = false) {
  const notes = [];
  const waiting = [];
  for (const entry of said) {
    if (entry.to !== key && entry.to !== "all") continue;
    const receipt = run.receipts.get(`${entry.id}|${key}`);
    const state = receipt ? receipt.state : live || (isFlow && run.end?.paused) ? (isFlow ? "sent" : "delivered") : "missed";
    if (entry.kind === "note") {
      const responder = receipt && receipt.by ? person(receipt.by) : null;
      notes.push({
        id: entry.id,
        text: String(entry.value || ""),
        to: entry.to,
        time: entry.time,
        state,
        round: receipt ? receipt.round : null,
        step: receipt ? receipt.step : "",
        visit: receipt ? receipt.visit : null,
        by: receipt ? receipt.by : "",
        responder: responder ? responder.name : "",
        responderShort: responder ? responder.short : "",
        reply: receipt && state === "answered" ? receipt.message : "",
        outcome: receipt ? receipt.outcome : "",
        revision: receipt ? receipt.revision : "",
        evidence: receipt ? receipt.evidence : null,
        raw: receipt ? receipt.raw : "",
      });
    } else if (!receipt && live) {
      waiting.push({ id: entry.id, kind: entry.kind, value: String(entry.value || "") });
    } else if (receipt && receipt.state === "refused") {
      notes.push({ id: entry.id, text: receipt.message, to: entry.to, time: entry.time, state: "refused", round: receipt.round });
    } else if (entry.kind !== "stop" && (!receipt || receipt.state === "missed")) {
      // A setting that never got its next round: said plainly rather than left to vanish.
      const what = entry.kind === "effort" ? `Effort: ${effortName(entry.value) || "the default"}` : `${entry.kind === "model" ? "Builder" : "Reviewer"}: ${entry.value ? person(entry.value).name : "nobody"}`;
      notes.push({ id: entry.id, text: what, to: entry.to, time: entry.time, state: "missed", round: receipt ? receipt.round : null, setting: true });
    }
  }
  return { notes, waiting };
}

function ended(run, live) {
  // A workflow that finished with nothing verified is neither done-and-checked nor a failure.
  if (run.end) return run.end.stopped ? "stopped" : run.end.state === "unverified" ? "unverified" : run.end.ok ? "done" : "failed";
  if (!run.meta) return "draft";
  return live ? "running" : "interrupted";
}

function totals(run) {
  const agents = [...run.agents.values()];
  const used = sum(agents);
  return {
    ...used,
    agents: agents.length,
    working: agents.filter((agent) => agent.started && !agent.finished).length,
  };
}

function you(text) {
  return { id: "you", kind: "you", text: String(text || "").trim() };
}

// ---------------------------------------------------------------- a build

function numbered(run, prefix) {
  const found = [];
  for (const agent of run.agents.values()) {
    if (!agent.id.startsWith(prefix)) continue;
    const number = Number(agent.id.slice(prefix.length));
    if (Number.isInteger(number) && number > 0) found.push([number, agent]);
  }
  return found.sort((a, b) => a[0] - b[0]);
}

// The engine's own rule (BuildJob.reviewer_of): a model from another provider when there is one.
export function reviewerOf(builder, reviewers) {
  const provider = String(builder || "").split(":")[0];
  for (const choice of reviewers) if (String(choice).split(":")[0] !== provider) return choice;
  return reviewers[0] || "";
}

// "3 failed, 44 passed in 0.52s" or "Ran 47 tests ... FAILED (failures=3)": counts when the
// check's last line gives them, nothing when it does not.
export function testCounts(detail) {
  const text = String(detail || "");
  const passed = text.match(/(\d+) passed/);
  const failed = text.match(/(\d+) failed/);
  const errors = text.match(/(\d+) errors?/);
  if (passed || failed) {
    const bad = (failed ? Number(failed[1]) : 0) + (errors ? Number(errors[1]) : 0);
    const good = passed ? Number(passed[1]) : 0;
    return { passed: good, total: good + bad };
  }
  return null;
}

// The same recorded verdict must cover the checks and selected revision in
// the timeline and the graph. A model's free text is never an approval.
export function approvedReview(run, agent) {
  const match = agent?.id.match(/^(?:(b\d+)\.)?review-(\d+)$/);
  if (!match || !agent.finished || !agent.ok) return false;
  const [, lane, visit] = match;
  const label = lane ? lane + "." : "";
  const latest = numbered(run, label + "round-").at(-1)?.[0];
  const verdict = agent.review;
  if (latest !== Number(visit) || !verdict?.revision || verdict.approved !== true ||
      !Array.isArray(verdict.findings) || verdict.findings.length) return false;
  const checks = run.checks.filter((c) => c.name.startsWith(label) && c.round === latest);
  const attempt = run.end?.attempts?.find((a) => a.builder === (lane || "b1"));
  return checks.length === (run.meta.checks || []).length &&
    checks.every((c) => c.status === "PASS" && c.revision === verdict.revision) &&
    (!run.end || (attempt || run.end).revision === verdict.revision);
}

function take(run, index, live, said) {
  const meta = run.meta;
  const count = Math.max(1, meta.builders || 1);
  const label = count === 1 ? "" : `b${index + 1}.`;
  const key = `b${index + 1}`;
  const rounds = numbered(run, `${label}round-`);
  const reviews = numbered(run, `${label}review-`);
  const round = rounds.length ? rounds[rounds.length - 1][0] : 0;
  const planned = spell((meta.team || [])[index]) || "codex";
  // Who sits here now: a model can be changed while the run works, from its next round.
  const builderModel = rounds.length ? modelOf(rounds[rounds.length - 1][1]) : planned;
  const reviewedBy = reviews.length ? modelOf(reviews[reviews.length - 1][1]) : "";
  const reviewerModel = reviewedBy || reviewerOf(planned, (meta.reviewers || []).map(spell));
  const efforts = meta.efforts || {};
  const heard = saidTo(run, said, key, live && !run.end);
  const names = meta.checks || [];
  const mine = run.checks.filter((check) => (label ? check.name.startsWith(label) : true));
  const latest = mine.filter((check) => check.round === round);
  const builderAgent = rounds.length ? rounds[rounds.length - 1][1] : null;
  const reviewAgent = (reviews.find(([number]) => number === round) || [])[1] || null;
  // An agent's last words can be partial or contradictory. Only the engine
  // records an approval. Older logs can still explain explicit refusals.
  const verdict = reviewAgent?.finished && (reviewAgent.review || jsonIn(reviewAgent.text));
  const attempt = ((run.end && run.end.attempts) || []).find((one) => one.builder === key);
  const failing = latest.filter((check) => check.status !== "PASS");
  const approved = approvedReview(run, reviewAgent);

  let phase = "planned";
  let why = "";
  if (run.end) {
    const state = attempt ? attempt.state : run.end.state;
    why = attempt ? attempt.reason : String(run.end.final || "");
    phase =
      state === "passed"
        ? "passed"
        : state === "stopped"
          ? "stopped"
          : /another builder passed first/.test(why)
            ? "beaten"
            : "failing";
  } else if (!run.meta.draft) {
    if (!live) phase = round ? "stopped" : "planned";
    else if (run.receipts.has(`stop|${key}`)) phase = "stopped"; // this take alone was stopped
    else if (!round) phase = "waiting";
    else if (builderAgent && !builderAgent.finished) phase = "building";
    else if (reviewAgent && !reviewAgent.finished) phase = "reviewing";
    else if (latest.length < names.length && !reviewAgent) phase = "testing";
    else if (!failing.length && (!reviewerModel || approved)) phase = "passed";
    else phase = "back";
  }

  const builder = seat(
    `${key}.builder`,
    builderModel,
    "builds",
    count === 1 ? (round > 1 ? `builds it · round ${round} of ${meta.rounds}` : "builds it") : `builds Take ${LETTERS[index]}`,
    rounds.map(([, agent]) => agent),
    { slot: `agent:${index}`, round, rounds: meta.rounds || 0, seat: key },
  );
  builder.effort = builder.effort || efforts[key] || meta.effort || "";
  builder.notes = heard.notes;
  builder.waiting = heard.waiting;
  builder.state =
    phase === "building"
      ? "working"
      : phase === "passed"
        ? "done"
        : phase === "failing"
          ? "failed"
          : phase === "stopped" || phase === "beaten"
            ? "stopped"
            : phase === "planned"
              ? "planned"
              : "waiting";
  if (phase === "testing") builder.now = ["The tests are running"];
  if (phase === "reviewing") builder.now = ["Waiting for the review"];
  if (phase === "waiting") builder.now = [meta.planner ? "Waiting for the plan" : "Starting"];

  const tests = {
    id: `${key}.tests`,
    kind: "tests",
    state: phase === "testing" ? "running" : latest.length ? (failing.length ? "failing" : "passing") : "none",
    round,
    names,
    results: latest.map((check) => ({
      name: label ? check.name.slice(label.length) : check.name,
      status: check.status,
      detail: check.detail,
    })),
    counts: latest.length === 1 ? testCounts(latest[0].detail) : null,
    history: mine.map((check) => ({ ...check, name: label ? check.name.slice(label.length) : check.name })),
  };

  const members = [builder, tests];
  let reviewer = null;
  if (reviewerModel) {
    reviewer = seat(
      `${key}.reviewer`,
      reviewerModel,
      "reviews",
      count === 1 ? "reviews it" : `reviews Take ${LETTERS[index]}`,
      reviews.map(([, agent]) => agent),
      { slot: "review", seat: "review" },
    );
    reviewer.effort = reviewer.effort || efforts.review || "";
    const findings = verdict && Array.isArray(verdict.findings) ? verdict.findings.map(String) : [];
    reviewer.verdict = approved ? "approved" : verdict?.approved === false ? "back" : "";
    reviewer.findings = findings;
    reviewer.said = reviewer.verdict === "back" ? primaryRejectionFinding(findings) || "Did not approve." : reviewer.verdict ? "Approved." : "";
    reviewer.state = reviewer.live
      ? "working"
      : reviewer.verdict
        ? "done"
        : phase === "planned"
          ? "planned"
          : phase === "stopped" || phase === "beaten" || phase === "failing"
            ? "stopped"
            : "waiting";
    if (reviewer.state === "waiting") reviewer.now = ["Reviews once the tests pass"];
    members.push(reviewer);
    // What a reviewer sent back stands under it, as its own small thing.
    if (reviewer.verdict === "back") {
      members.push({ id: `${key}.review`, kind: "review", under: reviewer.id, text: findings.join(" "), count: findings.length, round: reviews[reviews.length - 1][0] });
    }
  }

  // Why the work last went back to its builder, if it did.
  let back = "";
  if (round > 1 || phase === "back") {
    const before = phase === "back" ? round : round - 1;
    const earlier = mine.filter((check) => check.round === before && check.status !== "PASS");
    const sentBack = reviews.find(([number]) => number === before);
    const refused = sentBack && jsonIn(sentBack[1].text);
    if (earlier.length) back = `${earlier.length === 1 ? "A check" : `${earlier.length} checks`} failed`;
    else if (refused && refused.approved === false) back = "The reviewer sent it back";
  }

  return {
    id: key,
    kind: "group",
    type: "take",
    title: count === 1 ? "The work" : `Take ${LETTERS[index]}`,
    alone: count === 1, // the only take: drawn without a frame around it
    phase,
    why,
    round,
    rounds: meta.rounds || 0,
    back,
    branch: attempt ? attempt.branch : count === 1 ? meta.branch || "" : "",
    files: attempt ? attempt.files_changed : run.end && count === 1 ? run.end.files_changed : null,
    chosen: Boolean(run.end && run.end.ok && attempt && attempt.branch === run.end.branch),
    members,
    flow: "row",
    notes: heard.notes,
    waiting: heard.waiting,
    stopping: heard.waiting.some((item) => item.kind === "stop"),
  };
}

function buildGraph(run, live, said) {
  const meta = run.meta;
  const count = Math.max(1, meta.builders || 1);
  const takes = [];
  for (let index = 0; index < count; index += 1) takes.push(take(run, index, live, said));
  if (count === 1 && run.end && run.end.ok) takes[0].chosen = true;
  const columns = [[you(meta.task)]];
  const links = [];
  let from = "you";
  if (meta.planner) {
    const agent = run.agents.get("plan");
    const planner = seat("plan", spell(meta.planner), "plans", "writes the plan", agent ? [agent] : [], {
      slot: "plan",
      seat: "plan",
    });
    planner.effort = planner.effort || (meta.efforts || {}).plan || meta.effort || "";
    planner.state = !agent ? (meta.draft ? "planned" : live ? "waiting" : "stopped") : agent.finished ? (agent.ok ? "done" : "failed") : "working";
    const column = [planner];
    if (agent && agent.finished && agent.ok && agent.text.trim()) {
      column.push({ id: "plan.text", kind: "plan", text: agent.text, points: planPoints(agent.text) });
    }
    columns.push(column);
    links.push({ from: "you", to: "plan", kind: "flow" });
    from = "plan";
  }
  columns.push(takes);
  for (const one of takes) links.push({ from, to: one.id, kind: "flow" });
  const chosen = takes.find((one) => one.chosen);
  const over = Boolean(run.end) || (!live && !meta.draft);
  const tried = takes.find((one) => one.kind === "group" && one.round);
  let why = "";
  if (chosen) why = chosen.why;
  else if (run.end && run.end.stopped) why = "It was stopped before anything passed. What had been committed is still on its branch.";
  else if (run.end) why = String(run.end.final || "").replace(/\s*·\s*branch\s+\S+\s*$/, "").replace(/^[a-z_]+:\s*/, "");
  else if (over) why = "It was cut short before it finished: the app or the Mac stopped while it was working.";
  const result = {
    id: "result",
    kind: "result",
    state: chosen ? "chosen" : over ? "none" : "open",
    stopped: Boolean(!chosen && (over && (!run.end || run.end.stopped))),
    take: chosen ? chosen.id : tried ? tried.id : "",
    title: chosen ? (count === 1 ? "It passed" : `${chosen.title} is chosen`) : "",
    files: chosen ? chosen.files : null,
    why,
    count,
    checks: (meta.checks || []).length,
    reviewed: Boolean((meta.reviewers || []).length),
  };
  // Before it starts, one agent on its own needs no picture of where the result will stand.
  if (!(meta.draft && count === 1)) {
    columns.push([result]);
    for (const one of takes) links.push({ from: one.id, to: "result", kind: one.chosen ? "chosen" : "flow" });
  }
  return { columns, links };
}

// The numbered or bulleted lines of a plan, for the small card that stands beside its author.
export function planPoints(text) {
  const points = [];
  for (const line of String(text || "").split("\n")) {
    const match = line.match(/^\s*(?:\d+[.)]|[-*])\s+(.*\S)/);
    if (match) points.push(match[1].replace(/[*`_]/g, ""));
  }
  return points;
}

// ---------------------------------------------------------------- a swarm

function swarmMembers(run, live, rows, protocol = "divide") {
  const meta = run.meta;
  const independent = protocol === "independent" || meta?.protocol === "independent";
  const children = new Map();
  for (const row of rows) {
    if (row.role === "plan") continue;
    const parent = row.parent ?? "";
    if (!children.has(parent)) children.set(parent, []);
    children.get(parent).push(row);
  }
  const done = (id) => {
    const agent = run.agents.get(id);
    return Boolean(agent && agent.finished);
  };

  function member(row) {
    const kids = children.get(row.id) || [];
    const model = row.model ? `${row.provider}:${row.model}` : row.provider;
    const planning = run.agents.get(`${row.id}:plan`);
    const own = run.agents.get(row.id);
    const challenge = run.agents.get(`${row.id}:challenge`);
    // A worker's tile says what its lead gave it to do, as soon as the lead has said.
    const siblings = children.get(row.parent ?? "") || [];
    const given = kids.length ? "" : independent ? (challenge ? "first report + peer challenge" : "independent first report") : partGiven(run, row.id, row.parent, siblings.indexOf(row));
    const one = seat(
      row.id,
      model,
      kids.length ? "leads" : "works",
      kids.length ? (independent ? `reconciles ${kids.length}` : `leads ${kids.length}`) : given || "takes one part",
      [planning, own, challenge].filter(Boolean),
      { slot: `layer:${row.layer}`, layer: row.layer },
    );
    if (!kids.length) {
      if (challenge) {
        one.state = challenge.finished ? (challenge.ok ? "done" : "failed") : "working";
        if (one.state === "working") one.now = ["Challenging peer reports", ...one.now.slice(-1)];
      } else {
        one.state = !own ? (meta.draft ? "planned" : live || run.end ? "waiting" : "stopped") : own.finished ? (own.ok ? "done" : "failed") : "working";
      }
      if (one.state === "waiting" && run.end) one.state = "stopped";
      return one;
    }
    const waiting = kids.filter((kid) => !done(kid.id)).length;
    const challengesWaiting = independent ? kids.filter((kid) => !done(`${kid.id}:challenge`)).length : 0;
    if (own && own.finished) one.state = own.ok ? "done" : "failed";
    else if (own) one.state = "working";
    else if (planning && !planning.finished) one.state = "working";
    else if (planning || (independent && kids.some((kid) => Boolean(run.agents.get(kid.id))))) one.state = run.end || !live ? "stopped" : "waiting";
    else one.state = meta.draft ? "planned" : live ? "waiting" : "stopped";
    one.said = own && own.finished ? firstWords(own.text) : "";
    if (one.state === "working") {
      one.now = own
        ? [independent ? "Reconciling evidence and dissent" : "Writing the answer from the reports", ...one.now.slice(-1)]
        : ["Splitting the work into parts"];
    }
    if (one.state === "waiting") {
      const line = independent
        ? waiting
          ? `Waiting for ${waiting} of ${kids.length} independent reports`
          : challengesWaiting
            ? `Waiting for ${challengesWaiting} of ${kids.length} peer challenges`
            : "Reading frozen reports and challenges"
        : !planning
          ? "Waiting to start"
          : waiting
            ? `Waiting for ${waiting} of ${kids.length} reports`
            : "Reading the reports";
      one.now = [line];
    }
    return one;
  }

  function team(row, top) {
    const kids = children.get(row.id) || [];
    const members = kids.map((kid) => ((children.get(kid.id) || []).length ? team(kid, false) : member(kid)));
    const lead = top ? null : member(row);
    const seats = flatSeats(members);
    return {
      id: `team:${row.id}`,
      kind: "group",
      type: "team",
      title: top ? "The team" : `${lead.who.short}'s team`,
      lead,
      members,
      flow: "grid",
      phase: seats.some((one) => one.state === "working")
        ? "working"
        : seats.length && seats.every((one) => one.state === "done")
          ? "done"
          : seats.some((one) => one.state === "failed")
            ? "failing"
            : "waiting",
    };
  }

  const root = (children.get("") || rows.filter((row) => row.role === "lead"))[0];
  if (!root) return null;
  const kids = children.get(root.id) || [];
  const lead = member(root);
  if (!kids.length) lead.role = "answers";
  const nested = kids.some((kid) => (children.get(kid.id) || []).length);
  const group = kids.length ? team(root, true) : null;
  const groups = !group ? [] : nested ? group.members : [group];
  return { lead, groups };
}

function swarmGraph(run, live) {
  const columns = [[you(run.meta.question)]];
  const links = [];
  const team = swarmMembers(run, live, (run.meta.tree || []).filter((row) => row && row.id));
  if (!team) return { columns, links };
  const { lead, groups } = team;
  columns.push([lead]);
  links.push({ from: "you", to: lead.id, kind: "flow" });
  if (groups.length) {
    columns.push(groups);
    for (const group of groups) links.push({ from: lead.id, to: group.id, kind: "flow" });
    for (const group of groups) links.push({ from: group.id, to: "answer", kind: "flow" });
  } else {
    links.push({ from: lead.id, to: "answer", kind: "flow" });
  }
  const checks = run.checks.map((check) => ({ name: check.name, status: check.status, detail: check.detail }));
  columns.push([
    {
      id: "answer",
      kind: "answer",
      state: run.end ? (run.end.ok ? "done" : run.end.stopped ? "stopped" : "failed") : "open",
      text: run.end ? firstWords(run.end.final, 320) : "",
      checks,
      by: lead.who.short,
      // Nothing checked it, so nothing puts a tick on it.
      stamp: run.end && run.end.ok && !checks.length ? "Not verified: nothing had to pass." : "",
      verified: Boolean(run.end && run.end.ok && checks.length && checks.every((check) => check.status === "PASS")),
    },
  ]);
  return { columns, links };
}

// ---------------------------------------------------------------- a workflow

// Every step that can be got to from `start`. Steps in `stopAt` are not gone past.
function reach(start, edges, stopAt = new Set()) {
  const seen = new Set([start]);
  const waiting = [start];
  while (waiting.length) {
    const here = waiting.pop();
    if (stopAt.has(here) && here !== start) continue;
    for (const edge of edges) {
      if (edge.from === here && !seen.has(edge.to)) {
        seen.add(edge.to);
        waiting.push(edge.to);
      }
    }
  }
  return seen;
}

// The steps in the order a walk from `start` first meets them.
function walkOrder(start, edges) {
  const seen = [start];
  const waiting = [start];
  while (waiting.length) {
    const here = waiting.shift();
    for (const edge of edges) {
      if (edge.from === here && !seen.includes(edge.to)) {
        seen.push(edge.to);
        waiting.push(edge.to);
      }
    }
  }
  return seen;
}

const STEP_WORDS = { plan: "writes the plan", agent: "works on it", build: "builds it", review: "reviews it", verify: "must approve it", summary: "writes it up", swarm: "leads the team" };

// swarm.build_tree assigns a layer in round-robin order, rotating the models within
// each parent's team. These ids must match the calls written for this visit.
function workflowTeam(root, node) {
  const layers = node.layers || [1, node.workers.length];
  const rows = [{ id: root, layer: 0, provider: node.model, parent: null }];
  let parents = rows.slice();
  for (let layer = 1; layer < layers.length; layer++) {
    const workers = [];
    for (let i = 0; i < layers[layer]; i++) {
      const parent = parents[i % parents.length].id;
      const index = Math.floor(i / parents.length);
      workers.push({ id: `${parent}.${index + 1}`, parent, layer, provider: node.workers[index % node.workers.length] });
    }
    rows.push(...workers);
    parents = workers;
  }
  return rows;
}

// A workflow (flow.py), drawn from its own description (`spec` in run_started) and from the
// steps it has visited. A stretch of steps that loop is one take: whoever does the work, what
// judges it, and the way back. With a repository there is a take for each checkout.
function flowGraph(run, live, said) {
  const meta = run.meta;
  const spec = meta.spec || {};
  const nodes = (Array.isArray(spec.nodes) ? spec.nodes : []).filter((node) => node && node.id);
  const edges = Array.isArray(spec.edges) ? spec.edges : [];
  const columns = [[you(meta.task)]];
  const links = [];
  if (!nodes.length) return { columns, links };
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const kind = (id) => byId.get(id).kind;
  const order = walkOrder(nodes[0].id, edges).filter((id) => byId.has(id));
  const fork = meta.repo ? order.find((id) => kind(id) === "build") || "" : "";
  const deliver = order.find((id) => kind(id) === "deliver") || "";
  const merge = order.find((id) => kind(id) === "merge") || "";
  const ends = new Set([deliver]);
  const inTakes = fork ? reach(fork, edges, ends) : new Set();
  const pastMerge = merge ? reach(merge, edges, ends) : new Set();
  const pastDeliver = deliver ? reach(deliver, edges) : new Set();
  const seats = fork && Array.isArray(meta.lanes) && meta.lanes.length ? meta.lanes : fork ? ["b1"] : [];
  const lanes = byId.get(fork)?.adaptive && run.shared?.length
    ? seats.filter((lane) => run.shared.some((part) => part.lane === lane)) : seats;
  const over = Boolean(run.end) || (!live && !meta.draft);
  const bounds = meta.bounds || {};
  const isTest = (id) => kind(id) === "check" || (kind(id) === "verify" && Boolean(byId.get(id).command));
  const isJudge = (id) => kind(id) === "review" || (kind(id) === "verify" && !byId.get(id).command);
  const agentsOf = (id, lane) => [...run.agents.values()].filter((agent) => agent.step === id && agent.lane === lane);
  const visitsOf = (id, lane) => run.steps.filter((step) => step.step === id && step.lane === lane);
  // How many times a step can be visited: once, and once more for each time an edge leads back.
  // 0 when the log does not say (a run from before the engine wrote its bounds down).
  const most = (id) => {
    let total = 1;
    for (const edge of edges) {
      if (edge.to !== id) continue;
      const when = edge.when === "fail" || edge.when === "refused" ? "fail" : "pass";
      const limit = bounds[`${edge.from}>${edge.to}:${when}`] ?? edge.max;
      if (limit) total += limit;
      else if (reach(id, edges).has(edge.from)) return 0; // a loop whose limit is not known here
    }
    return total;
  };
  const lastVisit = (id, lane) => visitsOf(id, lane).reduce((highest, step) => Math.max(highest, step.visit), 0);
  const stateOf = (last) => (!last ? (meta.draft || over ? "planned" : "waiting") : !last.finished ? (live ? "working" : "stopped") : last.outcome === "pass" ? "done" : last.outcome === "stopped" ? "stopped" : "failed");
  const recovery = nodes.some((node) => node.kind === "plan" && node.recovery);
  const repairs = (id) => id === "repair" && kind(id) === "build";
  const partOf = (node, last, lane) => (last && last.job) || jobLine(node.instructions || "") ||
    (node.recovery ? "plans recovery" : repairs(node.id) ? (merge ? "repairs the merged change" : "repairs the change") : STEP_WORDS[node.kind] || node.kind);

  const trunkHeard = saidTo(run, said, "trunk", live && !run.end, true);

  // One step done by one agent, standing on its own: a planner, a summary.
  function lone(id, role) {
    const node = byId.get(id);
    const visits = visitsOf(id, "");
    const last = visits[visits.length - 1];
    const one = seat(`t.${id}`, (last && last.model) || node.model || "", role, partOf(node, last, ""), agentsOf(id, ""), { step: id, lane: "" });
    one.effort = one.effort || (last && last.effort) || node.effort || "";
    one.state = stateOf(last);
    if (last && last.outcome === "error") one.error = one.error || last.detail;
    one.notes = trunkHeard.notes.filter((note) => note.step === id);
    return one;
  }

  // A team inside one step: the lead, and its workers with the part each was given.
  function team(id, lane) {
    const node = byId.get(id);
    const visits = visitsOf(id, lane);
    const last = visits[visits.length - 1];
    const root = `${lane ? `${lane}.` : ""}${id}-${last ? last.visit : 1}`;
    const { lead, groups } = swarmMembers(run, live, workflowTeam(root, node), node.protocol || "divide");
    for (const one of flatSeats([lead, ...groups])) {
      one.step = id;
      one.lane = lane;
      if (!one.runs.length && over) one.state = stateOf(last) === "planned" ? "planned" : "stopped";
    }
    lead.effort = lead.effort || node.effort || "";
    lead.state = stateOf(last);
    if (!lane) lead.notes = trunkHeard.notes.filter((note) => note.step === id);
    return { lead, groups };
  }

  // A stretch of steps as one take: who does the work, what judges it, and the way back.
  function stretch(lane, ids, index, count, title) {
    const key = lane || "work";
    const label = lane ? `${lane}.` : "";
    const mine = run.steps.filter((step) => step.lane === lane && ids.includes(step.step));
    const current = mine.length && !mine[mine.length - 1].finished ? mine[mine.length - 1] : null;
    const lastDone = [...mine].reverse().find((step) => step.finished);
    const ending = lane && run.end ? (run.end.lanes || []).find((one) => one.lane === lane) : null;
    const testIds = ids.filter(isTest);
    const workIds = ids.filter((id) => !isTest(id) && !isJudge(id));
    const round = workIds.length ? lastVisit(workIds[0], lane) : 0;
    const rounds = workIds.length ? most(workIds[0]) : 0;
    const heard = saidTo(run, said, lane || "trunk", live && !run.end, true);

    let phase = "planned";
    let why = "";
    if (run.end) {
      const state = lane ? (ending ? ending.state : run.end.paused ? "paused" : mine.length ? "stopped" : "planned")
        : run.end.paused ? "paused" : run.end.state;
      why = lane ? (ending ? ending.reason : "") : endedBy(run.end);
      phase = { paused: "paused", parked: "passed", merged: "passed", done: "passed", passed: "passed", unverified: "passed", lost: "beaten", failed: "failing", stopped: "stopped", broke: "stopped", held: "stopped", "out of budget": "stopped", planned: "planned" }[state] || "stopped";
    } else if (!meta.draft) {
      if (!live) phase = mine.length ? "stopped" : "planned";
      else if (lane && run.receipts.has(`stop|${lane}`)) phase = "stopped";
      else if (!mine.length) phase = "waiting";
      else if (current) phase = isTest(current.step) ? "testing" : isJudge(current.step) ? "reviewing" : "building";
      else if (lastDone && lastDone.outcome === "fail") phase = "back";
      else if (lastDone?.outcome === "error") phase = "failing";
      else if (lastDone?.outcome === "stopped") phase = "stopped";
      else if (lastDone?.outcome === "pass" && edges.some((edge) => edge.from === lastDone.step && (edge.to === deliver || edge.to === merge) && edge.when !== "fail" && edge.when !== "refused")) phase = "passed";
      else phase = "waiting";
    }

    const members = [];
    let first = null;
    for (const id of ids) {
      const node = byId.get(id);
      const visits = visitsOf(id, lane);
      const last = visits[visits.length - 1];
      if (isTest(id)) {
        if (id !== testIds[0]) continue; // every command that must pass stands on one card
        const all = run.checks.filter((check) => testIds.some((name) => check.name === `${label}${name}`));
        const latest = testIds.map((name) => [...all].reverse().find((check) => check.name === `${label}${name}`)).filter(Boolean);
        const failing = latest.filter((check) => check.status !== "PASS");
        const strip = (check) => ({ ...check, name: check.name.slice(label.length) });
        members.push({
          id: `${key}.tests`,
          kind: "tests",
          state: phase === "testing" ? "running" : latest.length ? (failing.length ? "failing" : "passing") : "none",
          round,
          names: testIds,
          results: latest.map(strip),
          counts: latest.length === 1 ? testCounts(latest[0].detail) : null,
          history: all.map(strip),
        });
      } else if (isJudge(id)) {
        const agents = agentsOf(id, lane);
        const asked = agents[agents.length - 1];
        const verdict = asked && asked.finished ? jsonIn(asked.text) : null;
        const part = node.kind === "review" ? (count === 1 ? "reviews it" : `reviews Take ${LETTERS[index]}`) : partOf(node, null, lane);
        const judge = seat(`${key}.${id}`, node.model || "", "reviews", part, agents, { step: id, lane });
        judge.effort = judge.effort || (last && last.effort) || node.effort || "";
        const superseded = run.end?.gates?.[id] === "stale" ||
          mine.slice(mine.lastIndexOf(last) + 1).some((step) => workIds.includes(step.step));
        judge.verdict = !last?.finished ? "" : last.outcome === "pass" && !superseded ? "approved" : last.outcome === "fail" ? "back" : "";
        judge.findings = verdict && Array.isArray(verdict.findings) ? verdict.findings.map(String) : [];
        judge.said = judge.verdict === "back" ? primaryRejectionFinding(judge.findings) || last.detail || "Did not approve." : judge.verdict ? "Approved." : "";
        if (last && last.outcome === "error") judge.error = judge.error || last.detail;
        judge.state = judge.live
          ? "working"
          : judge.verdict
            ? "done"
            : last && last.finished && last.outcome === "error"
              ? "failed"
              : phase === "planned"
                ? "planned"
                : ["stopped", "beaten", "failing", "passed"].includes(phase)
                  ? "stopped"
                  : "waiting";
        if (judge.state === "waiting") judge.now = [testIds.length ? "Looks once the checks pass" : "Looks when the work is in"];
        members.push(judge);
        if (judge.verdict === "back") members.push({ id: `${key}.${id}.back`, kind: "review", under: judge.id, text: judge.findings.join(" "), count: judge.findings.length, round: last.visit });
      } else if (node.kind === "swarm") {
        const { lead, groups } = team(id, lane);
        lead.role = "builds";
        members.push(lead, ...groups);
        first = first || lead;
      } else {
        const takeModel = (last && last.model) || (Array.isArray(node.models) && node.models.length && lane ? node.models[index % node.models.length] : node.model) || "";
        const visit = last ? last.visit : 0;
        // A step with a role of its own goes by the name it was given in the workflow.
        const what = node.kind === "agent" ? [id, (last && last.job) || jobLine(node.instructions || "")].filter(Boolean).join(" · ") : partOf(node, last, lane);
        const part = what + (visit > 1 ? ` · visit ${visit}${most(id) ? ` of ${most(id)}` : ""}` : "");
        const worker = seat(`${key}.${id}`, takeModel, node.recovery ? "plans" : "builds", part, agentsOf(id, lane), { step: id, lane, round: 0, rounds: 0 });
        worker.effort = worker.effort || (last && last.effort) || node.effort || "";
        worker.state = stateOf(last);
        if (last && last.outcome === "error") worker.error = worker.error || last.detail;
        members.push(worker);
        // An optional repair must not appear to be running or done just
        // because the merged candidate is being tested or has passed.
        if (!(lane === "m" && (recovery || repairs(id)))) first = first || worker;
      }
    }
    if (first) {
      first.waiting = heard.waiting;
      // The one who does the work stands for the whole take: waiting while it is judged.
      if (first.state !== "working" && first.state !== "failed") {
        first.state = { passed: "done", failing: "failed", stopped: "stopped", beaten: "stopped", planned: "planned", building: "working" }[phase] || "waiting";
      }
      if (phase === "testing") first.now = ["The checks are running"];
      if (phase === "reviewing") first.now = ["Waiting for the verdict"];
      if (phase === "waiting" && !mine.length) first.now = ["Starting"];
    }
    const stretchSeats = flatSeats(members);
    for (const note of heard.notes) {
      if (note.step && !ids.includes(note.step)) continue;
      let target = note.step ? stretchSeats.find((one) => one.step === note.step) : null;
      if (!target) {
        target =
          stretchSeats.find((one) => one.state === "working") ||
          (phase === "reviewing" || phase === "testing"
            ? stretchSeats.find((one) => one.role === "reviews" && one.state === "waiting")
            : null) ||
          first ||
          stretchSeats[0] ||
          null;
      }
      if (target) target.notes = [...(target.notes || []), note];
    }
    const lastFail = [...mine].reverse().find((step) => step.finished && step.outcome === "fail");
    const back = lastFail && (round > 1 || phase === "back") ? (isTest(lastFail.step) ? "A check failed" : "It was sent back") : "";
    const main = String(meta.branch || "");
    const branch = !lane ? "" : ending && ending.branch ? ending.branch : lane === "m" || seats.length === 1 ? main : `${main}-${lane}`;
    return {
      id: key,
      kind: "group",
      type: "take",
      title,
      alone: count === 1,
      phase,
      why,
      round,
      rounds,
      back,
      branch,
      files: null,
      chosen: Boolean(lane && run.end && run.end.branch && branch === run.end.branch),
      members,
      flow: "row",
      notes: heard.notes,
      waiting: heard.waiting,
      stopping: heard.waiting.some((item) => item.kind === "stop"),
    };
  }

  let from = ["you"];
  const add = (column, ids) => {
    columns.push(column);
    for (const source of from) for (const id of ids) links.push({ from: source, to: id, kind: "flow" });
    from = ids;
  };

  // Before the takes (or, with no repository, the whole of it): planners and teams stand on
  // their own; everything else between them is one stretch of work.
  const before = order.filter((id) => !inTakes.has(id) && !pastDeliver.has(id));
  let pending = [];
  let stretches = 0;
  const flush = () => {
    if (!pending.length) return;
    stretches += 1;
    const group = stretch("", pending, 0, 1, "The work");
    group.id = stretches === 1 ? "work" : `work${stretches}`;
    add([group], [group.id]);
    pending = [];
  };
  for (const id of before) {
    if (kind(id) === "plan") {
      flush();
      const planner = lone(id, "plans");
      const column = [planner];
      const wrote = agentsOf(id, "").filter((agent) => agent.finished && agent.ok && agent.text.trim()).pop();
      if (wrote) column.push({ id: `t.${id}.text`, kind: "plan", text: wrote.text, points: planPoints(wrote.text) });
      add(column, [planner.id]);
    } else if (kind(id) === "swarm") {
      flush();
      const { lead, groups } = team(id, "");
      add([lead], [lead.id]);
      add(groups, groups.map((group) => group.id));
    } else if (kind(id) === "summary") {
      flush();
      const writer = lone(id, "sums up");
      add([writer], [writer.id]);
    } else pending.push(id);
  }
  flush();

  let chosen = null;
  if (fork) {
    const each = order.filter((id) => inTakes.has(id) && !pastMerge.has(id) && id !== deliver && id !== merge);
    // Work shared out into parts: each take goes by its part's name, and one that depends on
    // another says whose work it is waiting for.
    const partOfLane = (lane) => (run.shared || []).find((one) => one.lane === lane) || null;
    const takes = lanes.map((lane, index) => {
      const part = partOfLane(lane);
      const one = stretch(lane, each, index, lanes.length, lanes.length === 1 ? "The work" : part && part.part ? part.part : `Take ${LETTERS[index]}`);
      const needs = part && Array.isArray(part.needs) ? part.needs.map((need) => (partOfLane(need) || {}).part || need) : [];
      one.needs = needs;
      const builder = one.members.find((member) => member.kind === "seat");
      if (needs.length && builder && !one.round && ["waiting", "planned", "stopped"].includes(one.phase)) {
        if (live && !run.end) {
          one.phase = "waiting";
          builder.state = "waiting";
          builder.now = [`Waits for ${needs.join(" and ")} to be accepted`];
        }
      }
      return one;
    });
    add(takes, takes.map((one) => one.id));
    const joined = order.filter((id) => pastMerge.has(id) && id !== deliver && id !== merge);
    if (merge && joined.length) {
      const together = stretch("m", joined, 0, 2, "Merged");
      add([together], [together.id]);
      chosen = together.chosen ? together : null;
    } else chosen = takes.find((one) => one.chosen) || null;
    for (const one of takes) {
      if (run.end && one.chosen) one.files = run.end.files_changed ?? null;
    }
    if (merge && run.end && run.end.branch) for (const one of takes) one.chosen = false;
    const passed = Boolean(run.end && run.end.ok && run.end.branch);
    const delivered = Boolean(run.end && run.end.branch);
    const tried = chosen || takes.find((one) => one.round);
    const heads = { unverified: "Finished, not verified", "out of budget": "Out of budget", stopped: "Stopped", failed: delivered ? "Delivered, but not passing" : "Nothing passed" };
    let why = "";
    if (run.end) why = endedBy(run.end);
    else if (over) why = "It was cut short before it finished. It can be carried on from where it was.";
    columns.push([
      {
        id: "result",
        kind: "result",
        state: passed ? "chosen" : over ? "none" : "open",
        stopped: Boolean(over && (!run.end || run.end.stopped)),
        head: run.end?.paused ? "Paused" : run.end ? heads[run.end.state] || "" : over ? "Cut short" : "",
        take: tried ? tried.id : "",
        title: passed ? (lanes.length === 1 || merge ? "It passed" : `${chosen ? chosen.title : "One take"} is chosen`) : "",
        files: run.end ? (run.end.files_changed ?? null) : null,
        why,
        count: lanes.length,
        checks: nodes.filter((node) => node.kind === "check").length,
        reviewed: nodes.some((node) => node.kind === "review" || node.kind === "verify"),
      },
    ]);
    for (const source of from) links.push({ from: source, to: "result", kind: chosen && source === chosen.id ? "chosen" : "flow" });
    from = ["result"];
  } else {
    const gates = run.end && run.end.gates ? Object.entries(run.end.gates) : [];
    const state = run.end ? run.end.state : "";
    const stamps = { unverified: "Not verified: nothing had to pass.", failed: "Not accepted.", stopped: "Stopped before it was verified.", "out of budget": "Out of budget before it was verified." };
    const seats = flatSeats(columns.flat());
    const author = [...seats].reverse().find((one) => one.role !== "reviews" && one.role !== "sums up") || seats[0];
    columns.push([
      {
        id: "answer",
        kind: "answer",
        state: !run.end ? (over ? "stopped" : "open") : state === "passed" || state === "unverified" ? "done" : run.end.stopped ? "stopped" : "failed",
        text: run.end ? firstWords(run.end.final, 320) : "",
        checks: gates.map(([name, how]) => ({ name: how === "not run" ? `${name} (never ran)` : name, status: how === "pass" ? "PASS" : "FAIL" })),
        by: author ? author.who.short : "",
        stamp: run.end?.paused ? "Paused at a checkpoint." : run.end ? (gates.length && state === "unverified" ? String(run.end.reason || "") : stamps[state] || "") : "",
        verified: state === "passed",
        waits: nodes.some((node) => node.kind === "verify") ? "Delivered once it has been verified." : "Delivered when the work is in.",
      },
    ]);
    for (const source of from) links.push({ from: source, to: "answer", kind: "flow" });
    from = ["answer"];
  }
  for (const id of order.filter((one) => pastDeliver.has(one) && one !== deliver && kind(one) === "summary")) {
    const writer = lone(id, "sums up");
    add([writer], [writer.id]);
  }
  return { columns, links };
}

// ---------------------------------------------------------------- side by side answers

function askGraph(run, live) {
  const meta = run.meta;
  const planned = Array.isArray(meta.agents) ? meta.agents : [];
  const seats = [];
  const seen = new Set();
  planned.forEach((entry, index) => {
    // A run names its agents by id ("claude-1"); a draft names the models it would ask.
    const text = String(entry);
    const id = meta.draft ? `${text.split(":")[0]}-${index + 1}` : text;
    seen.add(id);
    const agent = run.agents.get(id);
    const model = agent ? modelOf(agent) : meta.draft ? text : text.replace(/-\d+$/, "");
    seats.push(askSeat(id, model, agent, index, meta, live, run));
  });
  let index = seats.length;
  for (const agent of run.agents.values()) {
    if (seen.has(agent.id)) continue;
    seats.push(askSeat(agent.id, modelOf(agent), agent, index, meta, live, run));
    index += 1;
  }
  const columns = [[you(meta.question || (seats[0] && run.agents.get(seats[0].id)?.task) || "")]];
  // A reply in a conversation: what came before is one click away, not redrawn here.
  if (meta.continues) {
    columns[0].unshift({ id: "earlier", kind: "note", icon: "clock", title: "Carries on a conversation", text: "Each agent has what was said before.", actions: [{ act: "open-earlier", label: "Open what came before" }], run: meta.continues });
  }
  const links = [];
  if (seats.length === 1) {
    columns.push([seats[0]]);
    links.push({ from: "you", to: seats[0].id, kind: "flow" });
    const agent = run.agents.get(seats[0].id);
    if (agent && agent.finished && agent.text.trim()) {
      columns.push([{ id: "answer", kind: "answer", state: agent.ok ? "done" : "failed", text: firstWords(agent.text, 320), checks: [], by: seats[0].who.short, seat: seats[0].id }]);
      links.push({ from: seats[0].id, to: "answer", kind: "flow" });
    }
  } else if (seats.length) {
    const group = { id: "team:ask", kind: "group", type: "team", title: "Each answers on their own", members: seats, flow: "grid", phase: seats.some((one) => one.state === "working") ? "working" : "done", lead: null };
    columns.push([group]);
    links.push({ from: "you", to: group.id, kind: "flow" });
  }
  return { columns, links };
}

function askSeat(id, model, agent, index, meta, live, run) {
  const one = seat(id, model, "answers", "answers", agent ? [agent] : [], { slot: `ask:${index}` });
  one.state = !agent ? (meta.draft ? "planned" : live ? "waiting" : "stopped") : agent.finished ? (agent.ok ? "done" : "failed") : "working";
  if (one.state === "waiting" && run.end) one.state = "stopped";
  return one;
}

// ---------------------------------------------------------------- the graph

export function flatSeats(nodes, into = []) {
  for (const node of nodes) {
    if (!node) continue;
    if (node.kind === "seat") into.push(node);
    else if (node.kind === "group") {
      if (node.lead) into.push(node.lead);
      flatSeats(node.members, into);
    }
  }
  return into;
}

export function flatNodes(nodes, into = []) {
  for (const node of nodes) {
    if (!node) continue;
    into.push(node);
    if (node.kind === "group") {
      if (node.lead) into.push(node.lead);
      flatNodes(node.members, into);
    }
  }
  return into;
}

// `live` is whether a process is still writing the log (the server knows; the log cannot say).
// `said` is the run's inbox: what the person has told it while it works.
export function graphOf(run, live = false, said = []) {
  if (!run.meta) {
    return { mode: "", state: "empty", columns: [], links: [], seats: [], totals: totals(run), notes: [] };
  }
  const mode = run.mode || run.meta.mode;
  const shape = mode === "build" ? buildGraph(run, live, said) : mode === "swarm" ? swarmGraph(run, live) : mode === "flow" ? flowGraph(run, live, said) : askGraph(run, live);
  if (run.meta.draft && !String(run.meta.task || run.meta.question || "").trim()) {
    shape.columns = shape.columns.filter((column) => !(column.length === 1 && column[0].kind === "you"));
    shape.links = shape.links.filter((link) => link.from !== "you");
  }
  const seats = flatSeats(shape.columns.flat());
  if (!live && !run.meta.draft) {
    // Nobody is working once the run's process has gone, whatever the log last said.
    for (const one of seats) {
      one.live = false;
      if (one.state === "working" || one.state === "waiting") {
        one.state = "stopped";
        one.now = [];
        if (!one.said && one.runs.length) one.said = "Stopped before it finished.";
      }
    }
  }
  return {
    mode,
    state: run.meta.draft ? "draft" : ended(run, live),
    title: run.meta.name || "",
    task: String(run.meta.task || run.meta.question || ""),
    ...shape,
    seats,
    totals: totals(run),
    notes: run.notes.map((note) => note.message).filter(Boolean),
    final: run.end ? String(run.end.final || "") : "",
    // How a workflow ended, in the engine's own five words, and why.
    outcome: run.end ? String(run.end.state || "") : "",
    reason: run.end ? endedBy(run.end) : "",
  };
}

// ---------------------------------------------------------------- before it starts

// A proposal from /api/propose, as a run nobody has started: the same shape `graphOf` reads.
export function draftRun(proposal) {
  const run = createRun("");
  const request = (proposal && proposal.request) || {};
  const list = (value) =>
    (Array.isArray(value) ? value : String(value || "").split(/[,\s]+/)).map((item) => String(item).trim()).filter(Boolean);
  const mode = request.mode || "ask";
  const meta = { draft: true, mode, name: "", time: null };
  if (mode === "build") {
    const team = list(request.agent);
    Object.assign(meta, {
      task: request.text || "",
      builders: Math.max(Number(request.builders) || 1, team.length || 1),
      team,
      planner: request.plan || null,
      reviewers: list(request.review),
      rounds: Number(request.rounds) || 4,
      checks: String(request.checks || "")
        .split("\n")
        .map((line) => line.split("=")[0].trim())
        .filter(Boolean),
      repo: request.repo || "",
      effort: request.effort || "",
      efforts: request.efforts || {},
    });
    while (meta.team.length && meta.team.length < meta.builders) meta.team.push(meta.team[meta.team.length % team.length]);
  } else if (mode === "swarm") {
    Object.assign(meta, { question: request.text || "", tree: proposal.tree || [], layers: request.layers });
  } else {
    Object.assign(meta, { question: request.text || "", agents: list(request.agents) });
  }
  run.meta = meta;
  run.mode = mode;
  return run;
}

// ---------------------------------------------------------------- one seat, read closely

// Everything a seat's agents did, oldest first, for the inspector.
export function transcript(run, one) {
  const out = [];
  for (const id of one.runs || []) {
    const agent = run.agents.get(id);
    if (!agent) continue;
    const round = id.match(/(round|review)-(\d+)$/);
    out.push({
      kind: "start",
      id,
      label: id.endsWith(":plan")
        ? "Splitting the work"
        : id.endsWith(":challenge")
          ? "Peer challenge"
          : round
            ? `Round ${round[2]}`
            : "",
      task: agent.task,
      time: agent.started,
    });
    for (const part of agent.parts) out.push(part);
    if (agent.finished) {
      out.push({ kind: "end", ok: agent.ok, error: agent.error, seconds: agent.seconds, calls: agent.calls, cost: agent.priced ? agent.cost : null, time: agent.finished });
    }
  }
  return out;
}
