// A chronological reading of the same event fold that drives the graph.
// A successful model call means it answered. Only the engine decides a gate,
// and only the exact commit returned by /api/diff can offer acceptance.
import { limitSummary, promptHTML, stageLabel, stateLabel } from "./conversation.mjs";
import { approvedReview, jsonIn, nowLines, primaryRejectionFinding } from "./graph.mjs";
import { activity, money, person, plural, seconds } from "./people.mjs";
import { ICON, esc } from "./view.mjs";

const roles = {
  plan: ["Planning the work", "Planned the work"],
  build: ["Editing the code", "Updated the code"],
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
const brief = (text) => String(text || "").replace(/\s+/g, " ").trim().slice(0, 240);
const rev = (sha) => String(sha || "").slice(0, 8);

export function canAccept(run, change) {
  return Boolean(run.end?.ok && !run.end.stopped && run.end.revision &&
    run.end.revision === change?.revision && change?.accept && !change.kept && !change.error);
}

export function usageLabel(run, totals = {}) {
  const end = run.end;
  const calls = end?.calls ?? totals.calls;
  const authoritative = end && Object.hasOwn(end, "cost_usd");
  const amount = authoritative ? end.cost_usd : totals.priced ? totals.cost : null;
  const cost = money(amount, totals.estimated);
  return join([calls != null && plural(calls, "call"), calls > 0 && (cost || "Cost unknown"),
    end?.seconds != null && seconds(end.seconds)]);
}

export function canContinue(run) {
  return run?.mode === "ask" && run.end?.ok === true && !run.end.stopped && run.agents.size > 0 &&
    [...run.agents.values()].every((agent) => agent.canContinue && agent.ok);
}

function details(label, text) {
  if (!text) return "";
  return `<details><summary>${esc(label)}</summary><pre>${esc(text)}</pre></details>`;
}

function answerText(text) {
  // Only fenced code and inline code are formatted. Never render model HTML or fetch links.
  return String(text).split(/^\s*```[^\n]*$/m).map((part, i) => i % 2 ?
    `<pre>${esc(part.trimEnd().replace(/^\n/, ""))}</pre>` :
    esc(part).replace(/`([^`\n]+)`/g, "<code>$1</code>")).join("");
}

export function askHTML(run, live = false) {
  return [...run.agents.values()].map((agent) =>
    `<article class="chat-answer">${stageLabel(nameOf(modelOf(agent)) || "Answer")}
      <div>${answerText(agent.text || agent.error || (agent.finished ? "No text returned." : live ? nowLines(agent).at(-1) || "Working…" : "Interrupted before an answer was recorded."))}</div>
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

function checkEntry(check) {
  const pass = check.status === "PASS";
  const result = pass ? check.passedTests ? plural(check.passedTests, "test") + " passed" : "Passed"
    : check.status === "FAIL" ? "Failed" : check.status || "No verdict";
  const label = join([check.name, result]);
  const line = join([check.command, rev(check.revision)]);
  const more = details(pass ? "Test details" : "Failure output", check.feedback || check.detail);
  return entry(pass ? "pass" : "fail", label, line, more, check.seq);
}

function stepEntry(step, agents, live, end) {
  const finished = Boolean(step.finished);
  const failed = step.outcome === "fail" || step.outcome === "error";
  const active = !finished && live;
  const stopped = step.outcome === "stopped" || !finished && !live;
  const status = active ? "running" : stopped ? "stopped" : failed ? "fail" : step.outcome === "pass" ? "pass" : "note";
  const gate = ["review", "verify"].includes(step.type);
  const agent = agents.at(-1);
  const who = nameOf(step.model || (agent && modelOf(agent)));
  const lane = /^b\d+$/.test(step.lane) && step.lane !== "b1" ? `Attempt ${step.lane.slice(1)}` : "";
  const kind = roles[step.type] || [step.step, step.step];
  let action = kind[active ? 0 : 1];
  if (step.type === "build" && step.visit > 1) action = active ? "Repairing the change" : "Revised the change";
  if (gate && status === "pass") action = step.type === "review" ? "Approved the change" : "Verification passed";
  if (failed) action = gate && step.outcome === "fail" ? "Requested changes" : `${step.step} failed`;
  if (stopped) action = `${step.step} interrupted`;
  const independent = end?.independent?.[[step.lane, step.step].filter(Boolean).join(".")];
  const tag = independent === true ? "Independent review" : independent === false ? "Second look by a builder’s provider" : "";
  const findings = gate && step.outcome === "fail" && agent ? jsonIn(agent.text)?.findings : null;
  const current = agents.filter((one) => !one.finished);
  const doing = current.map((one) => {
    const line = nowLines(one).at(-1);
    return current.length > 1 ? join([nameOf(modelOf(one)), line || "Working"]) : line;
  }).filter(Boolean);
  const headline = join([who, lane, action]);
  const detail = active ? doing.join("\n") || step.job :
    failed || stopped ? step.detail || primaryRejectionFinding(findings) :
    join([tag, rev(step.revision), step.seconds != null && seconds(step.seconds)]);
  let more = "";
  if (Array.isArray(findings) && findings.length > 1) more += details("All review findings", findings.join("\n"));
  if (step.type === "swarm") {
    more += details("Team activity", agents.map((a) =>
      join([nameOf(modelOf(a)), a.id, a.error || (a.finished ? "Finished" : nowLines(a).at(-1) || "Working")])).join("\n"));
  } else if (agent) {
    more += agentDetails(agent, !gate);
    if (step.type === "build" && !failed && agent.ok && agent.text) {
      more = `<p class="chat-reply">${esc(brief(agent.text))}${agent.text.length > 240 ? "…" : ""}</p>` +
        agentDetails(agent, agent.text.length > 240);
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
  return entry(status, join([nameOf(modelOf(agent)), verdict]), detail, agentDetails(agent, !review), agent.seq);
}

export function timelineHTML(run, said, live) {
  const items = [];
  const add = (item, html) => items.push({ time: item.time || item.started, seq: item.seq ?? 0, html });
  for (const event of run.boundaries) {
    if (event.kind === "run_resumed") add(event, entry("resumed", "Resumed from checkpoint", limitSummary(event.limits)));
    else add(event, entry(event.paused ? "paused" : "stopped", event.paused ? "Paused" : event.state, event.reason));
  }
  const agents = [...run.agents.values()];
  if (run.mode === "flow") {
    for (const step of run.steps) {
      if (step.type === "deliver" && step.outcome === "pass") continue;
      // A check can finish, then be rejected for the wrong candidate. Only
      // collapse a matching verdict from this exact visit, including retries.
      const belongs = (event) => event.step === step.step && event.lane === step.lane &&
        (!event.visit || event.visit === step.visit) && (event.seq == null || step.seq == null ||
          event.seq > step.seq && (step.endSeq == null || event.seq < step.endSeq));
      if (step.finished && ["pass","fail"].includes(step.outcome) &&
          run.checks.some((c) => belongs(c) && c.status === step.outcome.toUpperCase() &&
            (!step.revision || c.revision === step.revision))) continue;
      const assigned = agents.filter(belongs);
      add(step, stepEntry(step, assigned, live, run.end));
    }
  } else if (run.mode !== "ask") {
    for (const agent of agents) add(agent, directEntry(agent, live, run));
  }
  for (const check of run.checks) add(check, checkEntry(check));
  for (const note of run.notes) {
    if (note.message) add(note, entry(note.kind === "error" ? "fail" : "note", note.message));
  }
  for (const note of said.filter((n) => n.kind === "note")) {
    const receipts = [...run.receipts].filter(([key]) => key.startsWith(note.id + "|")).map(([,value]) => value);
    add(note, promptHTML(note.value, join(["Steering note", note.to !== "all" && note.to,
      receipts.length ? "" : live || run.end?.paused ? "Sent" : "No receipt"])));
    for (const receipt of receipts) {
      const state = ({ answered: "Answered", received: "Received", read: "Read", missed: "Not used" })[receipt.state] || receipt.state;
      const title = join([state, nameOf(receipt.by), receipt.step || receipt.seat]);
      const body = receipt.state === "answered" || receipt.state === "missed" ? receipt.message : "";
      add(receipt, entry("note", title, body, details("Reply evidence", receipt.raw)));
    }
  }
  items.sort((a,b) => (Date.parse(a.time) - Date.parse(b.time)) || a.seq - b.seq);
  return items.map((item) => item.html).join("");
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
  const current = end?.revision && change?.revision === end.revision;
  const kept = current && change.kept;
  const ok = canAccept(run, change);
  const ref = String(run.meta?.destination?.ref || "").replace(/^refs\/heads\//, "");
  const label = kept ? "Changes accepted" : ok ? "Ready to accept" : state;
  const gates = Object.entries(end?.gates || {}).map(([name, status]) =>
    `<span class="chat-gate${status === "pass" ? " is-pass" : status === "fail" ? " is-fail" : ""}">${esc(name)} · ${esc(status)}</span>`).join("");
  const info = join([rev(end?.revision), usageLabel(run, totals)]);
  const reason = end?.reason || (!end ? "The worker ended without recording a result." : !end.ok ? end.final : "");
  const complete = end?.ok || end?.state === "unverified";
  const answerBlock = answer ? `<article class="chat-answer">${stageLabel(complete ? "Answer" : "Partial work")}<div>${answerText(answer)}</div></article>` : "";
  const why = run.mode === "ask" && end?.ok ? "" : reason;
  const target = run.meta.repo?.split("/").at(-1);
  const location = join([target, ref]);
  return `${answerBlock}<section class="chat-result${ok || kept ? " is-good" : ""}">
    <div class="chat-result-head"><strong>${ok || kept ? ICON.check : ""}${esc(label)}</strong><small>${esc(info)}</small></div>
    ${why && !ok && !kept ? `<p>${esc(why)}</p>` : ""}
    ${end?.summary ? `<p>${esc(end.summary)}</p>` : ""}
    ${gates ? `<div class="chat-gates">${gates}</div>` : ""}
    ${end?.branch && change?.stat ? `<pre class="chat-stat">${esc(change.stat.trim())}</pre>` : ""}
    ${end?.branch && change?.error ? `<p class="st-bad">${esc(change.error)}</p>` : ""}
    ${ok ? `<p>Apply this commit locally to <b>${esc(location)}</b>. Nothing will be pushed.</p>` :
      kept ? `<p>The current checkout contains this commit.</p>` :
      end?.branch && change && !change.error ? '<p>Available for inspection. Acceptance requires matching test and review evidence and a clean, unchanged destination.</p>' : ""}
    ${summary?.resumable ? `<p>Resume from the saved checkpoint. Completed calls count towards your limits. An unfinished step can repeat.</p>` : ""}
    <div class="chat-actions">
      ${end?.branch ? `<button class="st-btn" data-do="change">${ICON.code} View changes</button>` : ""}
      ${ok ? `<button class="st-btn is-main" data-do="keep" data-run="${esc(run.name)}" data-revision="${esc(change.revision)}"${busy ? " disabled" : ""}>${busy === "accept" ? "Accepting…" : "Accept changes"}</button>` : ""}
      ${run.mode === "flow" && end?.facts?.length ? '<button class="chat-link" data-do="summary">Summary</button>' : ""}
      ${complete && run.mode !== "ask" && !end?.branch && end?.final && !answer ? '<button class="chat-link" data-do="answer">View answer</button>' : ""}
    </div>
  </section>`;
}
