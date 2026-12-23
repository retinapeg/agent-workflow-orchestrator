// A chronological reading of the same event fold that drives the graph.
// A successful model call means it answered. Only the engine decides a gate,
// and only the exact commit returned by /api/diff can offer acceptance.
import { fileTeam, limitSummary, promptHTML, recoveryName, recoveryPlanner, stageLabel, stateLabel } from "./conversation.mjs";
import { checksOnly } from "./composer.mjs";
import { approvedReview, jsonIn, nowLines, primaryRejectionFinding } from "./graph.mjs";
import { activity, money, person, plural, seconds } from "./people.mjs";
import { ICON, esc } from "./view.mjs";

const roles = {
  plan: ["Planning the work", "Planned the work"],
  build: ["Working on the project", "Builder finished"],
  check: ["Running tests", "Ran tests"],
  review: ["Reviewing the change", "Reviewed the change"],
  verify: ["Verifying the answer", "Verified the answer"],
  agent: ["Working on your request", "Responded"],
  merge: ["Combining changes", "Combined changes"],
  deliver: ["Preparing the result", "Delivered the result"],
  summary: ["Summarising the work", "Summarised the work"],
  swarm: ["Coordinating the team", "Collected team findings"],
};
const join = (items) => items.filter(Boolean).join(" · ");
const modelOf = (agent) => [agent.provider, agent.model].filter(Boolean).join(":");
const nameOf = (model) => model ? person(model).name : "";
function requestedName(model) {
  const name = nameOf(model);
  if (!model?.startsWith("codex:") || name === "Codex") return name;
  return `${name.startsWith("Codex ") ? "" : "Codex · "}${name} requested`;
}
function agentName(agent) {
  if (agent.provider === "codex" && agent.reportedModel) return nameOf("codex:" + agent.reportedModel);
  return requestedName(modelOf(agent));
}
const brief = (text) => String(text || "").replace(/\s+/g, " ").trim().slice(0, 240);
const rev = (sha) => String(sha || "").slice(0, 8);
const elapsed = (value) => Number(value) < 1 ? "<1 s" : seconds(value);
const stepName = (name) => String(name || "").replace(/^b\d+\./, "").replace(/[_-]+/g, " ")
  .replace(/^./, (s) => s.toUpperCase()).replace(/^Javascript\b/, "JavaScript");

export function currentChange(run, change) {
  return Boolean(run.end?.ok && !run.end.stopped && run.end.revision &&
    run.end.revision === change?.revision && !change.error && change.stat !== "" &&
    change.revision !== run.meta?.base && change.revision !== change.base);
}

export function canAccept(run, change) {
  return currentChange(run, change) && Boolean(change.accept && !change.kept);
}

export function usageLabel(run, totals = {}, live = false) {
  const end = run.end;
  const calls = end?.calls ?? totals.calls;
  const authoritative = end && Object.hasOwn(end, "cost_usd");
  const incomplete = [...(run.agents?.values() || [])].some((a) => a.missingUsage || a.started && !a.finished);
  // Workflow spending is recorded before dispatch. Other modes sum just
  // reported charges, so a missing dispatch can make their totals partial.
  const uncertain = incomplete && !(run.mode === "flow" && authoritative);
  if (!calls && uncertain) return live ? "Waiting for usage" : "Usage not reported · Cost unknown";
  const amount = uncertain ? null : authoritative ? end.cost_usd : totals.priced ? totals.cost : null;
  const cost = money(amount, totals.estimated);
  return join([calls != null && plural(calls, "call"), calls > 0 && (cost || "Cost unknown"),
    end?.seconds != null && elapsed(end.seconds)]);
}

export function canContinue(run) {
  return run?.mode === "ask" && run.end?.ok === true && !run.end.stopped && run.agents.size > 0 &&
    [...run.agents.values()].every((agent) => agent.canContinue && agent.ok);
}

function details(label, text) {
  if (!text) return "";
  return `<details><summary>${esc(label)}</summary><pre>${esc(text)}</pre></details>`;
}

function inline(text) {
  return text.split(/(`[^`\n]+`)/g).map((part, i) => i % 2 ?
    `<code>${esc(part.slice(1, -1))}</code>` :
    esc(part).replace(/\*\*([^*\n]{1,240})\*\*/g, "<strong>$1</strong>")).join("");
}

// Render common answer structure locally. Every literal comes through esc.
// Links and images remain inert text, and code never receives inline formatting.
function answerText(text) {
  const result = [];
  let group = "", lines = [];
  function flush() {
    if (group === "pre") result.push(`<pre>${esc(lines.join("\n"))}</pre>`);
    else if (group === "ol" || group === "ul") {
      result.push(`<${group}>${lines.map((s) => `<li>${inline(s)}</li>`).join("")}</${group}>`);
    } else if (group) result.push(`<p>${inline(lines.join("\n"))}</p>`);
    lines = [];
    group = "";
  }
  for (const line of String(text).split(/\r?\n/)) {
    if (/^\s*```[^`]*$/.test(line)) {
      const opening = group !== "pre";
      flush();
      if (opening) group = "pre";
    } else if (group === "pre") lines.push(line);
    else if (!line.trim()) flush();
    else if (/^#{1,6}\s/.test(line)) {
      flush();
      result.push(`<h3>${inline(line.replace(/^#+\s+/, ""))}</h3>`);
    } else {
      const item = /^\s*([-*+]|\d+[.)])\s+(.+)/.exec(line);
      const next = !item ? "p" : /^\d/.test(item[1]) ? "ol" : "ul";
      if (next !== group) flush();
      group = next;
      lines.push(item ? item[2] : line);
    }
  }
  flush();
  return result.join("");
}

function responseText(agent, live, stopped) {
  if (agent.text) return agent.text;
  if (stopped && (!agent.error || /^stopped\.?$/i.test(agent.error))) return "Stopped before an answer was recorded.";
  return agent.error || (agent.finished ? "No text returned." :
    live ? nowLines(agent).at(-1) || "Working…" : "Interrupted before an answer was recorded.");
}

export function askHTML(run, live = false) {
  return [...run.agents.values()].map((agent) =>
    `<article class="chat-answer">${stageLabel(agentName(agent) || "Answer")}
      <div>${answerText(responseText(agent, live, run.end?.stopped))}</div>
      ${agent.text && agent.error ? `<p class="st-bad">${esc(agent.error)}</p>` : ""}
      ${agentDetails(agent, false)}</article>`).join("");
}

function agentDetails(agent, includeText = true) {
  const tools = agent.parts.filter((part) => part.kind === "tool" || part.kind === "code");
  const log = tools.map((part) => part.kind === "tool" ? activity(part.name, part.detail) :
    `Ran Python · exit ${part.exit ?? "unknown"}`).join("\n");
  const output = includeText ? agent.text : "";
  return details(plural(tools.length, "action"), log) + details("Agent response", output);
}

function entry(status, title, line = "", more = "", key = "") {
  const icon = { pass: ICON.check, fail: ICON.cross, stopped: ICON.stop, paused: ICON.pause,
    note: ICON.doc, running: "", resumed: ICON.play, waiting: ICON.clock }[status] || "";
  return `<div class="chat-event is-${esc(status)}" data-event="${esc(key)}">
    <i>${icon}</i><div><strong>${esc(title)}</strong>${line ? `<p>${esc(line)}</p>` : ""}${more}</div></div>`;
}

function noteEntry(note) {
  if (note.kind === "error") return entry("fail", note.message);
  if (note.what === "baseline" && note.status === "PASS" && note.passed_tests > 0 && !note.blocked) {
    const title = join(["Before building", stepName(note.name), plural(note.passed_tests, "test") + " passed",
      note.excluded_tests > 0 && `${note.excluded_tests} excluded`]);
    return entry("note", title, join([note.command, rev(note.revision)]), details("Test details", note.detail), note.seq);
  }
  if (note.what === "scope" && Array.isArray(note.paths) && note.paths.length) {
    const paths = note.paths.map((path) => /[\r\n\t]/.test(path) ? JSON.stringify(path) : path);
    const title = join([plural(paths.length, "file") + " changed", rev(note.revision)]);
    return paths.length === 1 ? entry("note", title, paths[0], "", note.seq)
      : entry("note", title, "", details("Changed files", paths.join("\n")), note.seq);
  }
  if (note.what === "waiting") {
    const [first, ...rest] = note.message.split(/(?<=\.) /);
    return entry("waiting", first.replace(/\.$/, ""), rest.join(" "), "", note.seq);
  }
  if (note.what === "waited") return entry("resumed", note.message.replace(/\.$/, ""), "", "", note.seq);
  return entry("note", note.message);
}

function checkEntry(check, diagnostic) {
  const pass = check.status === "PASS";
  if (pass && /^(?:b\d+\.)?untested$/.test(check.name) && check.command === "true") {
    return entry("note", "No automated tests", "Review only", "", check.seq);
  }
  const result = pass ? check.passedTests ? plural(check.passedTests, "test") + " passed" : "Passed"
    : check.status === "FAIL" ? "Failed" : check.status || "No verdict";
  const lane = (check.lane || check.name.split(".")[0]).match(/^b(\d+)$/);
  const stage = lane && lane[1] !== "1" ? `Take ${lane[1]}` : "";
  const label = join([stage, stepName(check.step || check.name), result]);
  const same = check.revision && check.revision === check.baseline?.revision;
  const comparison = same ? check.comparison?.replace(/^Against [a-f0-9]+ · /i, "")
    .replace(/failed on both revisions$/, "failed again") : check.comparison;
  const summary = diagnostic && !pass && check.detail?.split(" · Check blocked.")[0];
  const line = join([check.command, rev(check.revision), same && "Same commit as baseline", comparison,
    summary && brief(summary)]);
  const issue = !pass && check.feedback?.split("\n").find((s) =>
    /^\s*(?:[\w.]+(?:Error|Exception):|E\s+(?:assert|[\w.]+Error)|FAILED\s+\S+::)/.test(s));
  const reason = check.repairBlocked ? (diagnostic ? check.repairBlocked :
    `Automatic repair stopped because ${check.repairBlocked}.`) : issue;
  const group = (title, tests) => Array.isArray(tests) && tests.length ?
    [title, ...tests].join("\n") : "";
  const evidence = [
    check.baseline && `Baseline ${rev(check.baseline.revision)} · ${check.baseline.status} · ${check.baseline.detail}`,
    group("Newly failing", check.newFailures),
    group("Failed with different diagnostics", check.changedFailures),
    group("Failed on both revisions", check.existingFailures),
    group("Failed at the start and pass now", check.clearedFailures),
    group("Failed at the start and did not run again", check.lostFailures),
    Number.isInteger(check.localConnections) && `Sandboxed pytest · ${plural(check.localConnections, "local TCP connection")}`,
    check.feedback || check.detail,
  ].filter(Boolean).join("\n\n");
  const more = details(pass ? "Test details" : "Failure output", evidence);
  return entry(pass ? "pass" : "fail", label, line, (reason ? `<p class="chat-reply">${esc(check.repairBlocked ? reason : brief(reason))}</p>` : "") + more, check.seq);
}

function stepEntry(step, agents, live, end, scope, split, recovery) {
  const finished = Boolean(step.finished);
  const failed = step.outcome === "fail" || step.outcome === "error";
  const active = !finished && live;
  const stopped = step.outcome === "stopped" || !finished && !live;
  const empty = step.type === "build" && (scope ? !scope.paths.length : step.detail === "0 file(s) changed");
  const status = active ? "running" : stopped ? "stopped" : failed ? "fail" : step.outcome === "pass" && !empty ? "pass" : "note";
  const gate = ["review", "verify"].includes(step.type);
  const agent = agents.at(-1);
  const planning = recovery && step.step === recovery.id && step.type === "plan";
  const repairing = recovery && step.step === "repair" && step.type === "build";
  const who = step.type === "plan" && step.model?.startsWith("claude:claude-fable-") ? (agent?.reportedModel ?
    recoveryName("claude:" + agent.reportedModel) : recoveryName(step.model) + " requested") :
    agent && step.type !== "swarm" ? agentName(agent) : requestedName(step.model);
  const part = split && step.type === "build" && /^b\d+$/.test(step.lane);
  const lane = part ? `Builder ${step.lane.slice(1)}` :
    /^b\d+$/.test(step.lane) && step.lane !== "b1" ? `Take ${step.lane.slice(1)}` : "";
  const kind = roles[step.type] || [step.step, step.step];
  let action = kind[active ? 0 : 1];
  if (planning) action = active ? "Planning recovery" : "Planned recovery";
  if (step.type === "build") {
    const revised = repairing || step.visit > 1;
    if (active && revised) action = "Repairing the change";
    if (finished && empty) action = revised ? "No further changes" : "No files changed";
    if (finished && scope?.paths.length) action = revised ? "Revised the change" : "Updated the code";
  }
  if (gate && status === "pass") action = step.type === "review" ? "Approved the change" : "Verification passed";
  if (failed) action = planning ? "Recovery planning stopped" :
    gate && step.outcome === "fail" ? "Requested changes" : `${step.step} failed`;
  if (stopped) action = step.model && !agent && !step.agentStarted ? "No agent start recorded" : `${step.step} interrupted`;
  const independent = step.type === "review" &&
    (!end?.revision || step.revision === end.revision) ?
    end?.independent?.[[step.lane, step.step].filter(Boolean).join(".")] : undefined;
  const tag = independent === true ? "Independent review" : independent === false ? "Second look by a builder’s provider" : "";
  const findings = gate && step.outcome === "fail" && agent ? jsonIn(agent.text)?.findings : null;
  const current = agents.filter((one) => !one.finished);
  const doing = current.map((one) => {
    const line = nowLines(one).at(-1);
    return current.length > 1 || step.type === "swarm" ? join([agentName(one), line || "Working"]) : line;
  }).filter(Boolean);
  const headline = join([who, lane, action]);
  const activity = active ? doing.join("\n") || (!part && step.job) :
    failed || stopped ? step.detail || primaryRejectionFinding(findings) || agent?.error :
    join([tag, rev(step.revision), step.seconds != null && elapsed(step.seconds)]);
  const detail = part ? join([step.job, activity]) : activity;
  let more = "";
  if (Array.isArray(findings) && findings.length > 1) more += details("All review findings", findings.join("\n"));
  if (step.type === "swarm") {
    more += details("Team activity", agents.map((a) =>
      join([agentName(a), a.id, a.error || (a.finished ? "Finished" : nowLines(a).at(-1) || "Working")])).join("\n"));
  } else if (agent) {
    more += agentDetails(agent, !gate);
    if (step.type === "build" && !failed && !empty && agent.ok && agent.text) {
      // Keep long temporary paths out of the short update. The full plain text
      // remains available for inspection, without activating links from a model.
      const summary = agent.text.replace(/\[([^\]\n]{1,180})\]\((?:file:\/\/)?\/[^)\n]+\)/g, "$1");
      more = `<p class="chat-reply">${inline(brief(summary))}${summary.length > 240 ? "…" : ""}</p>` +
        agentDetails(agent, summary !== agent.text || summary.length > 240);
    }
  }
  return entry(status, headline, detail, more, step.seq);
}

function directEntry(agent, live, run) {
  const mode = run.mode;
  const review = agent.review;
  let verdict = "";
  let detail = agent.error || "";
  if (review) {
    verdict = approvedReview(run, agent) ? "Approved this revision" :
      review.approved ? "Approval does not match the current checks" : "Did not approve";
    detail = join([primaryRejectionFinding(review.findings), rev(review.revision)]);
  } else if (mode === "build") {
    const role = agent.id.includes("review") ? "review" : agent.id.includes("plan") ? "plan" : "build";
    verdict = roles[role][agent.ok ? 1 : 0];
  } else {
    verdict = join([agent.id, agent.ok ? "Responded" : "Researching"]);
  }
  const active = !agent.finished && live;
  const status = active ? "running" : !agent.finished ? "stopped" : agent.ok && (!review || approvedReview(run, agent)) ? "pass" : "fail";
  if (status === "fail" && !review) verdict = "Agent failed";
  if (status === "stopped") verdict = "Interrupted";
  if (active) detail = nowLines(agent).at(-1) || "";
  return entry(status, join([agentName(agent), verdict]), detail, agentDetails(agent, !review), agent.seq);
}

function teamBlock(run) {
  // Earlier attempts remain on the timeline, never as the reason this one stopped.
  const since = run.boundaries?.at(-1)?.seq || 0;
  return run.end?.state === "failed" && run.notes?.findLast((note) =>
    note.what === "team_blocked" && note.message && note.seq > since);
}

function scopeStop(run) {
  const end = run.end;
  if (end?.state !== "failed" || !run.meta?.spec?.nodes?.some((n) => n.kind === "build" && n.split)) return;
  const step = run.steps?.findLast((s) => s.type === "build" && s.outcome === "error" &&
    /^b\d+$/.test(s.lane) && s.detail && end.reason?.includes(s.detail));
  if (!step) return;
  const note = run.notes?.findLast((n) => n.warning === "undeclared" && n.lane === step.lane &&
    n.step === step.step && n.seq > step.seq && n.seq < step.endSeq && Array.isArray(n.paths) && n.paths.length);
  if (!note) return;
  const paths = note.paths.map((path) => JSON.stringify(path)).join(", ");
  return {step, message:`Builder ${step.lane.slice(1)} changed ${paths} outside its assignment. Stage stopped before merging the work.`};
}

export function timelineHTML(run, said, live) {
  const items = [];
  const reported = new Set();
  // A budget stop can appear in a note, every waiting step and the final result.
  const limitReason = !live && run.end?.state === "out of budget" && run.end.reason;
  const outside = scopeStop(run);
  const blocked = teamBlock(run);
  const add = (item, html) => items.push({ time: item.time || item.started, seq: item.seq ?? 0, html });
  for (const event of run.boundaries) {
    if (event.kind === "run_resumed") add(event, event.automatic
      ? entry("resumed", "Went on by itself", event.message)
      : entry("resumed", "Resumed from checkpoint", limitSummary(event.limits)));
    else add(event, entry(event.paused ? "paused" : "stopped", event.paused ? "Paused" : event.state, event.reason));
  }
  const agents = [...run.agents.values()];
  if (run.mode === "flow") {
    const split = run.meta?.spec?.nodes?.some((step) => step.kind === "build" && step.split);
    const recovery = recoveryPlanner(run.meta?.spec);
    const latestReview = new Map();
    for (const step of run.steps) {
      if (step.type === "review") latestReview.set([step.lane,step.step].join("."),step);
    }
    for (const step of run.steps) {
      if (step.type === "deliver" && step.outcome === "pass") continue;
      // A check can finish, then be rejected for the wrong candidate. Only
      // collapse a matching verdict from this exact visit, including retries.
      const belongs = (event) => event.step === step.step && event.lane === step.lane &&
        (!event.visit || event.visit === step.visit) && (event.seq == null || step.seq == null ||
          event.seq > step.seq && (step.endSeq == null || event.seq < step.endSeq));
      if (step.finished && run.checks.some((c) => belongs(c) &&
          (!step.revision || c.revision === step.revision) &&
          (["pass","fail"].includes(step.outcome) && c.status === step.outcome.toUpperCase() ||
            step.outcome === "error" && c.status === "FAIL" && c.repairBlocked && c.detail === step.detail))) continue;
      const assigned = agents.filter(belongs);
      const latest = latestReview.get([step.lane,step.step].join(".")) === step;
      const scope = step.type === "build" && run.notes.findLast((n) =>
        n.what === "scope" && Array.isArray(n.paths) && belongs(n));
      if (scope && !scope.paths.length && step.outcome === "pass") reported.add(scope);
      const duplicate = outside?.step === step || (limitReason && step.detail === limitReason) ||
        (step.type === "plan" && step.detail && run.notes.some((n) =>
          n.what === "team_blocked" && n.message === step.detail && n.seq > step.seq && n.seq < step.endSeq));
      const display = duplicate ? {...step, detail:""} : step;
      add(step, stepEntry(display, assigned, live, latest ? run.end : null, scope, split, recovery));
    }
  } else if (run.mode !== "ask") {
    for (const agent of agents) add(agent, directEntry(agent, live, run));
  }
  const diagnostic = checksOnly(run.meta?.spec);
  for (const check of run.checks) add(check, checkEntry(check, diagnostic));
  for (const note of run.notes) {
    if (note !== blocked && note.message && note.message !== limitReason && !reported.has(note)) add(note, noteEntry(note));
  }
  const deliveries = new Map();
  for (const note of said.filter((n) => n.kind === "note")) {
    const receipts = [...run.receipts].filter(([key]) => key.startsWith(note.id + "|")).map(([,value]) => value);
    const missed = receipts.find((receipt) => receipt.state === "missed");
    add(note, promptHTML(note.value, join(["Steering note", note.to !== "all" && note.to, missed ? missed.message :
      receipts.length ? "" : live || run.end?.paused ? "Sent as guidance. It cannot change models, team, limits or steps" : "No receipt"])));
    for (const receipt of receipts) {
      if (receipt === missed) continue;
      if (receipt.state === "received" && receipt.evidence?.type === "build") {
        const key = JSON.stringify([receipt.seat, receipt.step, receipt.visit, receipt.revision]);
        const group = deliveries.get(key) || { receipt, count: 0 };
        group.count++;
        deliveries.set(key, group);
        continue;
      }
      const state = ({ answered: "Replied to your note", received: "Received your note",
        read: "Read your note" })[receipt.state] || receipt.state;
      const title = join([nameOf(receipt.by) || stepName(receipt.step || receipt.seat), state]);
      const replied = receipt.state === "answered";
      add(receipt, entry("note", title, replied ? receipt.message : "",
        replied ? details("Reply evidence", receipt.raw) : "", receipt.seq));
    }
  }
  for (const {receipt, count} of deliveries.values()) {
    const builder = /^b\d+$/.test(receipt.seat) ? `Builder ${receipt.seat.slice(1)}` : stepName(receipt.step);
    add(receipt, entry("note", join([builder, count === 1 ? "Received your note" : `Received ${count} notes`]),
      "", "", receipt.seq));
  }
  items.sort((a,b) => (Date.parse(a.time) - Date.parse(b.time)) || a.seq - b.seq);
  return items.map((item) => item.html).join("");
}

function gateLabel(run, name, status) {
  const label = stepName(name);
  if (status !== "pass") return `${label} · ${status === "fail" ? "Failed" : status}`;
  const revision = checksOnly(run.meta?.spec) ? run.meta.base : run.end.revision;
  const latest = run.checks?.findLast((check) =>
    check.step === name || check.name === name);
  // A test count and review belong to exactly the commit that passed the gate.
  if (revision && latest?.revision === revision && latest.status === "PASS" && latest.passedTests) {
    const count = plural(latest.passedTests, "test") + " passed";
    return /^tests?$/i.test(label) ? count : join([label, count]);
  }
  const accepted = run.steps?.findLast((step) =>
    step.step === name && step.type === "review");
  if (revision && accepted?.revision === revision && accepted?.outcome === "pass") {
    const independent = run.end.independent?.[[accepted.lane,name].filter(Boolean).join(".")];
    if (independent === true) return "Independent review passed";
    if (independent === false) return "Second look passed";
  }
  return `${label} passed`;
}

// Resume is only the main action when it would do something different.
export function resumeLabel(resume) {
  return resume?.limit ? "Raise the limit" : resume?.same ? "Recheck" : "Resume";
}

// The first limit that would only stop the run again. ``resume.also`` lists any others.
export function limitToRaise(resume, limits, next) {
  if (!resume?.limit) return null;
  return Object.entries({ [resume.limit]: resume.least || 0, ...resume.also })
    .map(([key, least]) => ({ key, least }))
    .find(({ key, least }) => !(Number(next[key]) > Number(limits?.[key]) && Number(next[key]) >= least)) || null;
}

export function resultHTML(run, summary, change, totals, busy, answer) {
  const end = run.end;
  if (!end && !summary) return "";
  const checkFailure = run.mode === "swarm" && (summary?.outcome === "failed" || run.checks.some((check) => check.status !== "PASS"));
  const state = end?.paused ? "Paused" : end?.state === "out of budget" ? "Limit reached"
    : end?.stopped ? "Stopped" : end?.state === "unverified" ? "Finished without verification"
    : end?.ok && checkFailure ? "Checks failed"
    : end?.ok ? run.mode === "ask" ? "Answered" : summary?.outcome === "unverified" ? "Finished without verification" : "Finished"
    : end ? "Failed" : stateLabel(summary);
  const current = currentChange(run, change);
  const kept = current && change.kept;
  const ok = canAccept(run, change);
  const ref = String(run.meta?.destination?.ref || "").replace(/^refs\/heads\//, "");
  const baseline = end?.state === "failed" && !end.ok && summary?.baseline_failure;
  const diagnostic = run.mode === "flow" && checksOnly(run.meta?.spec);
  const opens = run.meta?.destination?.checkout && run.meta.spec;
  const canReopen = end?.state === "failed" && !end.ok && opens;
  // Under a dollar limit, a call whose cost was lost ends the run for good.
  const cannotGoOn = opens && summary && !summary.resumable &&
    (end ? ["stopped", "out of budget"].includes(end.state) : summary.state === "interrupted");
  const owned = teamBlock(run)?.owner?.length > 0;
  const canAllow = canReopen && owned;
  const canRecover = canReopen && !owned && run.mode === "flow" && fileTeam(run.meta.spec);
  const failure = end?.state === "failed" && !end.ok && summary?.team_failure;
  const canFix = diagnostic && canReopen && run.meta.spec.nodes.every((node) => {
    const check = run.checks.findLast((c) => (c.step || c.name) === node.id);
    return check?.sandboxed && check.revision === run.meta.base &&
      !check.repairBlocked && !check.environment && ["PASS", "FAIL"].includes(check.status);
  }) && Object.values(end.gates || {}).includes("fail");
  const label = diagnostic && end?.ok ? "Checks passed" : diagnostic && end?.state === "failed" ? "Checks failed"
    : owned ? "Needs your decision" : teamBlock(run) ? "Team blocked" :
      kept ? "Changes accepted" : ok ? "Ready to accept" : state;
  const again = summary?.resumable && summary.resume;
  // The same request from the current commit. Recovery needs the commit the run started on.
  const canPlanAgain = (canReopen || cannotGoOn) && !diagnostic && !owned && !baseline && !again?.limit &&
    run.mode === "flow" && run.meta.spec.nodes.some((node) => node.kind === "build");
  const planWork = run.mode === "ask" && run.canPlan && end?.ok && !end.stopped;
  const gates = Object.entries(end?.gates || {}).map(([name, status]) =>
    `<span class="chat-gate${status === "pass" ? " is-pass" : status === "fail" ? " is-fail" : ""}">${esc(gateLabel(run, name, status))}</span>`).join("");
  const info = join([rev(diagnostic ? run.meta.base : end?.revision), usageLabel(run, totals)]);
  const reason = end?.reason || (!end ? "The worker ended without recording a result." : !end.ok ? end.final : "");
  const complete = end?.ok || end?.state === "unverified";
  const answerBlock = answer ? `<article class="chat-answer">${stageLabel(complete ? "Answer" : "Partial work")}<div>${answerText(answer)}</div></article>` : "";
  const rejection = end?.state === "failed" && run.steps?.findLast((step) =>
    step.type === "review" && step.outcome === "fail" && end.gates?.[step.step] === "fail" &&
    step.detail && reason?.includes(step.detail));
  const blocked = end?.state === "failed" && run.checks?.findLast((c) =>
    c.repairBlocked && c.status === "FAIL" && reason?.includes(c.repairBlocked));
  // What the recorded steps say about a run from before the engine worded its own ending.
  const known = teamBlock(run)?.message || failure || baseline || (blocked ? `${stepName(blocked.step || blocked.name)} ${blocked.environment ? `stopped because ${blocked.repairBlocked}` : "must pass before this change can be accepted"}.` :
    rejection ? `The reviewer requested changes. ${rejection.detail}` : scopeStop(run)?.message);
  const why = diagnostic ? end?.ok ? "Tested in isolation. No project files were changed." : blocked?.repairBlocked || reason :
    known || (run.mode === "ask" && end?.ok ? "" : reason);
  const stop = !ok && !kept && (end?.stop || summary?.stop && { ...summary.stop, ...(known ? { what: known } : {}) });
  const target = run.meta.repo?.split("/").at(-1);
  const location = join([target, ref]);
  return `${answerBlock}<section class="chat-result${ok || kept ? " is-good" : ""}">
    <div class="chat-result-head"><strong>${ok || kept ? ICON.check : ""}${esc(label)}</strong><small>${esc(info)}</small></div>
    ${stop ? `<p>${esc(stop.what)}</p><p class="chat-meta">${esc(stop.where)}</p><p>${esc(stop.next)}</p>` :
      why && !ok && !kept ? `<p>${esc(why)}</p>` : ""}
    ${Object.entries(end?.night || {}).map(([name, said]) => `<p><strong>${esc(name)}</strong> · ${esc(said)}</p>`).join("")}
    ${canAllow ? "<p>Allow for one run opens a new plan with your permission in the request. Nothing starts until you approve.</p>" : ""}
    ${canRecover ? "<p>Preview recovery opens a new plan for the original task. The saved run stays intact. Nothing starts until you approve.</p>" : ""}
    ${planWork ? "<p>This answer was read-only. Preview the work and checks for your original request. Nothing starts until you approve.</p>" : ""}
    ${end?.summary ? `<p>${esc(end.summary)}</p>` : ""}
    ${gates ? `<div class="chat-gates">${gates}</div>` : ""}
    ${end?.branch && change?.stat ? `<pre class="chat-stat">${esc(change.stat.trim())}</pre>` : ""}
    ${end?.branch && change?.error ? `<p class="st-bad">${esc(change.error)}</p>` : ""}
    ${ok ? `<p>Apply this commit locally to <b>${esc(location)}</b>. Nothing will be pushed.</p>` :
      kept ? `<p>The current checkout contains this commit.</p>` :
      end?.branch && change && !change.error ? '<p>Available for inspection. Acceptance requires passing tests, independent scope review and a clean, unchanged destination.</p>' : ""}
    ${canPlanAgain ? "<p>Open a new plan makes a fresh plan for the same request from the current commit. Nothing starts until you approve.</p>" : ""}
    ${again ? `<p class="chat-meta">${esc(again.say)}</p>` : ""}
    <div class="chat-actions">
      ${canAllow ? `<button class="st-btn is-main" data-do="preview-owner" data-run="${esc(run.name)}"${busy ? " disabled" : ""}>Allow for one run</button>` : ""}
      ${canRecover ? `<button class="st-btn is-main" data-do="preview-recovery" data-run="${esc(run.name)}"${busy ? " disabled" : ""}>Preview recovery</button>` :
        baseline && canReopen ? `<button class="st-btn is-main" data-do="preview-local" data-run="${esc(run.name)}"${busy ? " disabled" : ""}>Preview local task</button>` : ""}
      ${canPlanAgain ? `<button class="st-btn${canRecover ? "" : " is-main"}" data-do="plan-again" data-run="${esc(run.name)}"${busy ? " disabled" : ""}>Open a new plan</button>` : ""}
      ${canFix ? `<button class="st-btn is-main" data-do="preview-fix" data-run="${esc(run.name)}"${busy ? " disabled" : ""}>Preview a fix</button>` : ""}
      ${planWork ? `<button class="st-btn is-main" data-do="plan-work" data-run="${esc(run.name)}"${busy ? " disabled" : ""}>Preview engineering plan</button>` : ""}
      ${end?.branch ? `<button class="st-btn" data-do="change">${ICON.code} View changes</button>` : ""}
      ${ok ? `<button class="st-btn is-main" data-do="keep" data-run="${esc(run.name)}" data-revision="${esc(change.revision)}"${busy ? " disabled" : ""}>${busy === "accept" ? "Accepting…" : "Accept changes"}</button>` : ""}
      ${run.mode === "flow" && end?.facts?.length ? '<button class="chat-link" data-do="summary">Summary</button>' : ""}
      ${complete && !diagnostic && run.mode !== "ask" && !end?.branch && end?.final && !answer ? '<button class="chat-link" data-do="answer">View answer</button>' : ""}
    </div>
  </section>`;
}
