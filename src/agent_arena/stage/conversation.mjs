// The conversation is another view of the same draft, checked request and run.
// This module is deliberately pure. It cannot launch, validate or mutate a workflow.
import { person, plural } from "./people.mjs";
import { ICON, esc } from "./view.mjs";
import { checksOnly, repairCap } from "./composer.mjs";

export const stageMark = `<svg viewBox="0 0 40 40" fill="none" stroke="currentColor" stroke-width="4.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
  <path d="M5 9l11 11L5 31"/><path d="M17 9l11 11-11 11" opacity=".56"/><path d="M27 31h8"/></svg>`;

export function startedRun(runs, reply) {
  // A short task can finish before the first poll. A process id can also be recycled.
  return runs.find((run) => run.pid === reply.pid && run.mode === reply.mode &&
    Date.parse(run.started) >= Date.parse(reply.asked_at));
}

export function canApprove(state, pendingText) {
  const { room, draft, busy, resolving, intentCard } = state;
  if (room.kind !== "draft" || busy || resolving || draft?.editing || pendingText.trim()) return false;
  if (["clarify", "diagnostics"].includes(intentCard?.kind)) return false;
  const proposal = draft?.proposal;
  const request = proposal?.request;
  const project = draft?.repo || "";
  if (request?.mode === "ask" && (request.cwd || "") !== project) return false;
  if ([request?.repo, request?.spec?.repo].some((path) => path && path !== project)) return false;
  if ((request?.mode === "build" || request?.spec?.nodes?.some((n) => n.kind === "build" || n.kind === "check")) &&
      (!project || !(request.repo || request.spec?.repo))) return false;
  return Boolean(proposal?.ready && proposal.revision && !draft.checking && !draft.error &&
    !draft.pendingLimits?.dirty && draft.text.trim() && proposal.request?.text === draft.text &&
    (!proposal.request.spec || proposal.request.spec.task === draft.text));
}

// Until when a run waits, on this Mac's clock.
export function waitLabel(waiting) {
  if (waiting?.for === "power") return "Waiting for the charger";
  const at = new Date(waiting?.until);
  return Number.isFinite(at.getTime())
    ? `Waiting until ${at.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}` : "Waiting";
}

export function stateLabel(run) {
  if (run.state === "running" && run.waiting) return waitLabel(run.waiting);
  if (run.paused) return "Paused";
  if (run.state === "done" && run.outcome === "failed") return "Checks failed";
  if (run.outcome === "out of budget") return "Limit reached";
  if (run.state === "done" && run.mode === "ask") return "Answered";
  if (run.research && run.outcome === "unverified") return "Session complete";
  if (run.state === "done" && run.outcome === "unverified") return "Unverified";
  return ({ running: "Working", done: "Finished", failed: "Failed", stopped: "Stopped",
    unverified: "Unverified", interrupted: "Interrupted" })[run.state] || run.state;
}

export function projectName(project, repo) {
  return project?.name || repo?.split("/").filter(Boolean).at(-1) || "Choose project";
}

export function titleOf(run) {
  if (run.label) return run.label;
  if (run.research && run.started) {
    const time = new Date(run.started);
    if (Number.isFinite(time.getTime())) return "Research · " + time.toLocaleTimeString();
  }
  return run.title || run.mode;
}

export function sidebarHTML({ projects, runs, room, draft, selectedRepo, parked = new Map() }, when) {
  const projectRows = projects.map((project) => {
    const current = project.path === selectedRepo;
    const available = project.exists !== false;
    const label = !available ? "Unavailable" : project.git === false ? "Read-only" : project.branch;
    return `<button class="chat-nav chat-project${current ? " is-here" : ""}" data-do="select-project"
      data-path="${esc(project.path)}" title="${esc(project.path)}"${available ? "" : " disabled"}>
      ${ICON.folder}<span>${esc(project.name)}</span>${current || !available || project.git === false ? `<small>${esc(label)}</small>` : ""}</button>`;
  });
  const history = runs.filter((r) => !r.archived);
  // Continued questions have their own run logs. Show the latest turn in the
  // sidebar. Search still includes every turn, including forks and pinned runs.
  const earlier = new Set(history.map((r) => r.continues).filter(Boolean));
  const show = history.filter((r) => !earlier.has(r.name) || r.name === room.name || r.pinned);
  function row(run) {
    const active = run.name === room.name;
    const title = titleOf(run);
    const state = stateLabel(run);
    const dot = run.paused ? "paused" : run.state;
    const path = run.project?.path;
    const where = [run.group, path ? projectName(projects.find((p) => p.path === path), path) : run.project?.name].filter(Boolean).join(" · ");
    // While a run waits, the time comes first. A row has too little room for all of it.
    const facts = run.state === "running" && run.waiting ? [state, where] : [where, state, when(run.started)];
    return `<div class="chat-row${active ? " is-here" : ""}">
      <button class="chat-run" data-do="open-run" data-name="${esc(run.name)}" title="${esc(title)}"${active ? ' aria-current="page"' : ""}>
        <i class="chat-dot is-${esc(dot)}" aria-label="${esc(state)}"></i>
        <span>${esc(title)}<small>${esc(facts.filter(Boolean).join(" · "))}</small></span>
      </button><button class="st-ib" data-do="session-menu" data-name="${esc(run.name)}" aria-label="Options for ${esc(title)}">${ICON.more}</button></div>`;
  }
  const pinned = show.filter((r) => r.pinned);
  const recent = show.filter((r) => !r.pinned);
  const draftRow = [draft, ...[...parked.values()].reverse()].map((item) => {
    const label = item?.text || item?.pendingText || item?.flow?.spec.name || item?.turns?.at(-1)?.text;
    if (!label) return "";
    const active = room.kind === "draft" && item === draft;
    const where = item.repo ? projectName(projects.find((p) => p.path === item.repo), item.repo) : "No project";
    return `<button class="chat-nav chat-draft${active ? " is-here" : ""}" data-do="open-draft" data-id="${esc(item.id)}"
      title="${esc(label)} · ${esc(item.repo || where)} · Unsaved draft in this window"${active ? ' aria-current="page"' : ""}>${ICON.compose}
      <span>${esc(label)}<small>Draft · ${esc(where)}</small></span></button>`;
  }).join("");
  return `<section><h2>Projects${projectRows.length ? `<button class="st-ib" data-do="add-project" aria-label="Add project" title="Add project">${ICON.plus}</button>` : ""}</h2>
      ${projectRows.join("") || `<button class="chat-nav chat-add" data-do="add-project">${ICON.folder}Add a project</button>`}</section>
    ${pinned.length ? `<section><h2>Pinned</h2>${pinned.map(row).join("")}</section>` : ""}
    <section><h2>Conversations</h2>${draftRow}${recent.map(row).join("")}
      ${!history.length && !draftRow ? '<p>Your conversations will appear here.</p>' : ""}</section>`;
}

export function promptHTML(text, label = "") {
  return `<div class="chat-prompt"><div>${esc(text)}</div>${label ? `<small>${esc(label)}</small>` : ""}</div>`;
}

export function stageLabel(title) {
  return `<div class="chat-heading"><span>${stageMark}</span>${esc(title)}</div>`;
}

export function welcomeHTML(draft, project) {
  const chosen = Boolean(draft.repo);
  const readOnly = project?.exists && project.git === false;
  const lines = readOnly ? [] : draft.proposal?.checks?.lines || [];
  const detected = lines.length ? `<details class="chat-discovery"><summary>${ICON.flask}${plural(lines.length, "test command")} ${esc(draft.proposal.checks.source)}${ICON.chevron}</summary>${lines.map((line) => `<code>${esc(line)}</code>`).join("")}</details>` : "";
  const status = draft.checking ? "Checking this project…" : !chosen || readOnly ? "" : !lines.length ?
    "You can supply a test command with your request." : "";
  const sub = readOnly ? "Ask read-only questions about this folder. Code changes need a Git project."
    : chosen ? "Ask about the code or describe a change. Review the plan before it runs."
    : "Choose a project to work on code, or ask a question without one.";
  return `<div class="chat-welcome">
    <div class="chat-symbol">${stageMark}</div>
    <h1>What would you like to work on?</h1>
    <p>${sub}</p>
    <button class="chat-choose" data-do="project" title="${esc(draft.repo || "Choose a local folder")}">
      ${ICON.folder}<span>${esc(projectName(project, draft.repo))}</span>${project?.branch ? `<small>${ICON.branch}${esc(project.branch)}</small>` : ""}${ICON.chevron}</button>
    ${detected}${draft.error ? `<p class="st-bad">${esc(draft.error)}</p>` : status ? `<p class="chat-muted">${esc(status)}</p>` : ""}
    ${project?.changes ? `<p class="chat-warning">${plural(project.changes, "uncommitted change")} excluded from builds.</p>` : ""}
  </div>`;
}

const roleNames = { plan: "Plan", build: "Implement", review: "Review", agent: "Answer",
  verify: "Verify", swarm: "Research", merge: "Merge", summary: "Summarise", deliver: "Deliver" };
const names = (list) => list.filter(Boolean).map((id) => esc(person(id).name)).join(", ");
const split = (text) => String(text || "").split(/[,\s]+/).filter(Boolean);
export function fileTeam(spec) {
  return Boolean(spec?.nodes?.some((n) => n.kind === "build" && n.split && n.require_files && n.takes > 1));
}
export function recoveryPlanner(spec) {
  return spec?.nodes?.find((n) => n.kind === "plan" && n.recovery);
}
export function repairLimit(spec) {
  const most = (spec.edges || []).filter((e) => e.to === "recover").map((e) => e.max || 1);
  return Math.min(Math.max(1, ...most), spec.limits?.cycles || 1);
}
export function canAdjustTeam(spec) {
  return fileTeam(spec) || Boolean(recoveryPlanner(spec));
}
export function recoveryName(model) {
  // A bare alias carries no evidence of the version the provider will run.
  const fable = /^claude:(?:claude-)?fable-(\d+)[.-](\d+)\b/i.exec(model);
  return fable ? `Claude Fable ${fable[1]}.${fable[2]}` : person(model).name;
}
function assigned(node) {
  if (!node.models?.length) return [node.model];
  return node.kind === "build" ? node.models.slice(0, node.takes || 1) : node.models;
}
function takeCount(node) {
  return (node.adaptive ? "up to " : "") + plural(node.takes, node.split ? "builder" : "attempt");
}
function roleRows(spec, request) {
  if (!spec) {
    if (request?.mode === "ask") return [["Answer", names(split(request.agents))]];
    if (request?.mode === "swarm") return [["Lead", names([request.models[0]])], ["Workers", names(split(request.models[1]))]];
    if (request?.mode === "build") return [["Plan", names([request.plan])], ["Implement", names(split(request.agent))], ["Review", names(split(request.review))]];
    return [];
  }
  const rows = [];
  const recovery = recoveryPlanner(spec);
  for (const node of spec.nodes) {
    if (node.command !== undefined || node.kind === "deliver") continue;
    if (node === recovery) {
      rows.push(["Recovery plan", esc(recoveryName(node.model)) + " requested"]);
      continue;
    }
    let who = names(assigned(node));
    if (node.kind === "plan" && /^claude:claude-fable-\d+-\d+/.test(node.model)) {
      who = esc(recoveryName(node.model)) + " requested";
    }
    if (node.kind === "merge") who = "Combine changes locally";
    if (node.takes > 1) who += ` · ${takeCount(node)}`;
    if (node.kind === "swarm") who += ` · ${node.protocol === "independent" ? "Independent reports and peer challenge" : "Lead and workers"}`;
    if (node.independent) who += " · Independent review required";
    if (node.access === "write") who += " · Can write files";
    const role = node.id === "repair" && node.kind === "build" ? "Repair" :
      node.kind === "agent" && node.access === "write" ? "Edit files" : roleNames[node.kind];
    rows.push([role || node.id, who]);
  }
  return rows;
}

// "8 hours", "7 hours 30 min" or "90 min".
export function duration(minutes) {
  if (!(minutes >= 120)) return `${minutes} min`;
  const rest = minutes % 60;
  return plural(Math.floor(minutes / 60), "hour") + (rest ? ` ${rest} min` : "");
}
// Repairs have no fixed number when a failed check may go back without one. Only overnight.
export function endless(spec) {
  return Boolean(spec?.overnight && spec.edges?.some((e) => e.when === "fail" && e.max == null));
}
// What happens when a check fails at night, with the tool that gets the second try.
export function nightRepairs(spec) {
  const step = spec.nodes.findLast((n) => n.kind === "build");
  const both = new Set((step?.models || []).map((m) => m.split(":")[0])).size > 1;
  const second = step?.other_tool ? person(step.other_tool).name : both ? "the other tool" : "";
  const stuck = second ? `If one makes no progress, ${second} gets one try. If that fails too, ` : "If one makes no progress, ";
  const cap = repairCap(spec);
  return `Repairs go on while they make progress${cap ? `, up to ${cap} in total` : ""}. ${stuck}the run sets that failure aside and goes on with the rest. A failing check never passes.`;
}
// On battery, an overnight run waits for the charger, unless it is told to start anyway.
export function batteryNote(spec, power) {
  if (!spec?.overnight || power?.plugged !== false) return "";
  const known = power.percent != null;
  const then = known && power.percent <= 20 ? ". Plug the Mac in soon" : " and waits once the battery is at 20%";
  return `This Mac is on battery${known ? ` at ${power.percent}%` : ""}. The run waits for the charger before it starts. ` +
    `“Start on battery” starts it now${then}.`;
}
export function limitSummary(limits, builder) {
  if (!limits) return "";
  if (limits.calls === 0) return `${limits.minutes} min · No model calls`;
  const capped = limits.usd != null && limits.usd !== "";
  return [limits.minutes && duration(limits.minutes), limits.calls && plural(limits.calls, "call"),
    builder?.split && builder.takes > 1 && takeCount(builder),
    limits.parallel && `${capped ? 1 : limits.parallel} at once`,
    capped ? `$${limits.usd} limit` : "No dollar limit"].filter(Boolean).join(" · ");
}

export function proposalHTML(draft, project, { ready, busy, input, resolving, power }) {
  const proposal = draft.proposal;
  const request = proposal?.request;
  const spec = request?.spec || draft.flow?.spec;
  const ask = request?.mode === "ask";
  const builds = request?.mode === "build" || spec?.nodes.some((n) => n.kind === "build");
  const builder = spec?.nodes.find((node) => node.kind === "build");
  const writers = builder ? assigned(builder).filter(Boolean) : split(request?.agent);
  const merged = builder?.split || spec?.nodes.some((n) => n.kind === "merge");
  const reviewers = spec ? spec.nodes.filter((n) => n.kind === "review").map((n) => n.model)
    : split(request?.review);
  // Overnight, a review with a second tool goes to the one that did not write the part.
  const covered = spec?.overnight && spec.nodes.some((n) => n.kind === "review" && n.other_tool);
  const lacksReview = builds && !covered && !reviewers.some((reviewer) => {
    if (!reviewer || !writers.length) return false;
    const different = (writer) => writer.split(":")[0] !== reviewer.split(":")[0];
    return merged ? writers.every(different) : writers.some(different);
  });
  const diagnostic = checksOnly(spec);
  const team = builder?.split && builder.takes > 1;
  const recovery = recoveryPlanner(spec);
  const repairs = recovery ? repairLimit(spec) : 0;
  const needsRepo = builds || diagnostic;
  const title = ask ? request.continue ? "Continue this conversation" : "Read-only question"
    : diagnostic ? "Project checks" : team ? "Engineering team" : builds ? "Proposed changes" : "Proposed workflow";
  const writes = spec?.nodes.some((n) => n.access === "write");
  const python = request?.mode === "swarm" && request.code || spec?.nodes.some((n) => n.kind === "swarm" && n.code);
  const protect = spec?.protect || request?.protect || [];
  const rows = roleRows(spec, request).filter(([,value]) => value);
  const commands = spec ? spec.nodes.filter((n) => n.command !== undefined)
    .map((n) => [n.id, n.command]) : (proposal?.checks?.lines || []).map((line) => {
      const sep = line.indexOf("=");
      return [line.slice(0, sep), line.slice(sep + 1)];
    });
  const needCommand = commands.some(([, cmd]) => !cmd);
  const issue = draft.pendingLimits?.dirty ? "Apply or discard your changes in Limits first."
    : !draft.repo && needsRepo ? "Choose a Git project to check this plan."
    : needCommand ? "Add a test command before you approve this plan."
    : draft.error || proposal?.problems?.[0];
  const head = proposal?.repo_head?.slice(0, 8);
  const projectInfo = [projectName(project, draft.repo), proposal?.repo_branch || project?.branch, head].filter(Boolean).join(" · ");
  const limits = spec?.limits;
  const cappedCodex = limits?.usd && spec.nodes.some((node) =>
    [...assigned(node), ...(node.workers || [])].some((m) => /^codex(:|$)/.test(m)));
  const caps = limits ? limitSummary(limits, builder) : proposal?.calls ? plural(proposal.calls, "call") + (request?.rounds ? ` · up to ${plural(request.rounds, "round")}` : "") : "";
  const back = spec?.edges?.filter((e) => e.when === "fail" || e.when === "refused") || [];
  const night = Boolean(spec?.overnight && limits);
  const goesOn = endless(spec);
  const battery = batteryNote(spec, power);
  const cap = repairCap(spec);
  // Overnight the loop cycles can be as many as the calls. Then the routes hold the number.
  const total = Math.min(limits?.cycles ?? Infinity, night ? back.reduce((sum, e) => sum + (e.max ?? Infinity), 0) : Infinity);
  const extra = limits && !diagnostic ? [goesOn ? cap ? `Up to ${plural(cap, "repair")} in total` : "No fixed number of repairs" : recovery ? repairs > 1 ? `Up to ${repairs} repairs within these limits` :
    "Up to one recovery within these limits" :
    back.length ? Number.isFinite(total) && `${plural(total, "repair")} in total` : "No repair loop",
    limits.retries != null && plural(limits.retries, "provider retry", "provider retries"),
    ].filter(Boolean).join(" · ") : "";
  const checking = draft.checking || resolving;
  const pending = input && !checking ? "Send or clear your edits to approve this plan." : "";
  const message = checking ? "Checking the proposal…" : issue ||
    (draft.editing ? "Send the replacement request or cancel the edit." : pending);
  const commandEditor = builds && draft.repo || commands.some(([, cmd]) => cmd) || !builds && needCommand;
  const source = draft.checkSource || proposal?.checks?.source;
  const checks = commands.filter(([,cmd]) => cmd).map(([id, cmd]) =>
    `<div class="chat-command"><span>${esc(id)}</span><code>${esc(cmd)}</code></div>`).join("");
  const limitsButton = spec ? `<button class="chat-link" data-do="limits">${draft.pendingLimits?.dirty ? "Pending limits" : "Edit limits"}</button>` : "";
  const canRead = split(request?.agents).some((model) => /^(claude|codex)(:|$)/.test(model));
  const note = ask ? (canRead ? (request.cwd ? "Read-only tools start in this project." : "Read-only tools start in an empty folder.") + " No code changes." : "No file tools. No code changes.")
    : diagnostic ? "Run each command on a fresh copy of this commit. No agents or edits to your project."
    : team ? (builder.require_files ? "Builders work in isolated checkouts with assigned files." +
      (spec.context === "none" ? "" : " Teammates can share handoff notes.") : "Each builder works on a separate part in an isolated checkout.") +
      (lacksReview || !commands.length ? "" : " Stage tests the combined changes before review. You decide whether to accept them.")
    : builds ? "Work starts from the last commit in an isolated checkout." + (lacksReview ? "" : " You decide whether to accept it.")
    : writes ? "File edits are confined to a separate work folder." : "";
  return `<article class="chat-plan">
    ${stageLabel(title)}
    ${night ? `<p class="chat-night"><strong>Overnight run</strong> · up to ${esc(duration(limits.minutes))} · up to ${plural(limits.calls, "agent call")}</p>` : ""}
    ${note ? `<p>${esc(note)}</p>` : ""}
    ${goesOn ? `<p>${esc(nightRepairs(spec))}</p>` : recovery ? `<p>If checks fail or review finds a defect, the planner can guide ${repairs > 1 ? `up to ${repairs} repairs` : "one repair"}. The revised change must pass checks and review.</p>` : ""}
    ${lacksReview ? '<p class="chat-warning">You can inspect the changes. Acceptance requires a review from a different provider.</p>' : ""}
    ${python ? '<p class="chat-warning">Workers may run Python.</p>' : ""}
    ${spec?.sandbox_checks === false && commands.length ? '<p class="chat-warning">These commands will run outside the sandbox.</p>' : ""}
    ${draft.turns?.length > 1 || (draft.turns?.length && draft.turns[0].text !== draft.text) ? `<details class="chat-request"><summary>Request to approve</summary><pre>${esc(draft.text)}</pre></details>` : ""}
    ${draft.repo ? `<button class="chat-repo" data-do="project" title="${esc(draft.repo)}">${ICON.folder}<span>${esc(projectInfo)}</span>${ICON.chevron}</button>` : ""}
    ${project?.changes && needsRepo ? `<p class="chat-warning">${plural(project.changes,"uncommitted change")} excluded.${builds ? " Acceptance requires a clean checkout." : ""}</p>` : ""}
    ${rows.length ? `<dl class="chat-roles">${rows.map(([role, who]) => `<div><dt>${esc(role)}</dt><dd>${who}</dd></div>`).join("")}</dl>` : ""}
    ${commandEditor ? `<div class="chat-section"><strong>Checks</strong>${source && source !== "none" ? `<small>${esc(source)}</small>` : ""}
      <button class="chat-link" data-do="edit-checks">${needCommand || !checks ? "Add command" : "Edit"}</button></div>${checks}` : ""}
    ${spec?.check_all ? '<p class="chat-meta">All suites run on the same commit before a repair decision.</p>' : ""}
    ${proposal?.failing_tests ? `<p class="chat-meta">${esc(proposal.failing_tests)}</p>` : ""}
    ${protect.length ? `<p class="chat-meta">Protected · ${esc(Array.isArray(protect) ? protect.join(", ") : protect)}</p>` : ""}
    ${caps ? `<div class="chat-section"><strong>Limits</strong>${limitsButton}</div><p>${esc(caps)}</p>` : ""}
    ${extra ? `<p class="chat-meta">${esc(extra)}</p>` : ""}
    ${!limits && request ? '<p class="chat-meta">No dollar limit</p>' : ""}
    ${limits?.usd != null && limits.usd !== "" ? '<p class="chat-meta">Based on API prices. A call in progress can exceed the limit.</p>' : ""}
    ${cappedCodex ? '<p class="chat-warning">If Codex does not confirm which model ran, Stage cannot verify the dollar limit and stops before another call.</p>' : ""}
    ${draft.rechecked ? `<p class="chat-warning">${esc(draft.rechecked)}</p>` : ""}
    ${proposal?.branch_notice ? `<p class="chat-warning">${esc(proposal.branch_notice)}</p>` : ""}
    ${proposal?.no_planner ? `<p class="chat-warning">${esc(proposal.no_planner)}</p>` : ""}
    ${message ? `<p class="${issue && !checking ? "chat-warning" : "chat-meta"}" role="status">${esc(message)}</p>` : ""}
    ${battery ? `<p class="chat-warning">${esc(battery)}</p>` : ""}
    <div class="chat-actions">
      ${!draft.repo && needsRepo ? `<button class="st-btn is-main" data-do="project">${ICON.folder} Choose project</button>` : ""}
      ${draft.text && !draft.editing ? `<button class="st-btn" data-do="edit-request"${busy || input || resolving ? " disabled" : ""}>Edit request</button>` : ""}
      ${battery ? `<button class="st-btn" data-do="start-on-battery" data-revision="${esc(proposal?.revision)}"${ready ? "" : " disabled"}>Start on battery</button>` : ""}
      <button class="st-btn is-main" data-do="start" data-revision="${esc(proposal?.revision)}"${ready ? "" : " disabled"}>${busy === "start" ? "Starting…" : ask ? "Approve & send" : battery ? "Approve & wait for the charger" : "Approve & run"}${ICON.arrow}</button>
    </div>
  </article>`;
}
