// The stage, connected to the engine. This file holds what is open (a run, or a room where a
// new piece of work is being put together), asks the local server for what it needs and turns
// every action on screen into one of the server's routes. Nothing here pretends: a control
// that is drawn calls a route that exists.

import { contextUsage, createRun, draftRun, feedAll, flatNodes, graphOf, transcript } from "./graph.mjs";
import { batteryNote, canAdjustTeam, canApprove, limitSummary, projectName, promptHTML, proposalHTML, sidebarHTML, stageLabel, stageMark, startedRun, stateLabel, waitLabel, titleOf, welcomeHTML } from "./conversation.mjs";
import { askHTML, canAccept, canContinue, currentChange, limitToRaise, resultHTML, resumeLabel, timelineHTML, usageLabel } from "./timeline.mjs";
import { diffHTML, queueSheetHTML, summarizeQueue, terminalDiffHTML, usageSheetHTML } from "./panels.mjs";
import { mountEvals } from "./evals.mjs";
import { mountResearch, researchHTML } from "./research.mjs";
import { renderAgentLogs } from "./agent-log.mjs";
import { EFFORTS, effortName, money, person, plural, seconds } from "./people.mjs";
import { ICON, Stage, avatar, esc } from "./view.mjs";
import {
  KINDS,
  LIMITS,
  addStep,
  checksOnly,
  commitPendingLimits,
  composerGraph,
  connect,
  countsRounds,
  cyclesHint,
  flowProposal,
  formLimits,
  includeProjectChecks,
  refreshProjectChecks,
  inspector,
  limitsHTML,
  moveStepPosition,
  pushHistory,
  removeStep,
  renameStep,
  switchCycles,
  template,
  undoHistory,
  withdrawn,
} from "./composer.mjs";

const root = document.getElementById("stage");
const $ = (name) => root.querySelector(`[data-el=${name}]`);
const HEADERS = { "Content-Type": "application/json", "X-Team-Watch": "1" };

const S = {
  told: new Set(), // runs that went on by themselves, said once per window
  power: null, // the Mac's power source, as the server last saw it
  runs: [],
  queue: { held: false, worker: false, items: [] },
  usageDays: 30,
  activeSheet: "",
  projects: [],
  models: [],
  providers: [],
  registry: { models: [], providers: [] }, // what the installed tools really list
  workflows: [],
  room: { kind: "draft" },
  run: null, // the open run, folded from its log
  offset: 0,
  draft: null,
  parked: new Map(), // Unsaved drafts in this window, never written to disk.
  selected: "",
  folded: new Set(),
  density: new Map(),
  changes: new Map(), // run name -> what /api/diff said about its result
  said: [], // the open run's inbox: what has been told to it while it works
  advanced: false,
  strip: true,
  stripWish: "",
  drawer: false,
  resolving: false,
  pendingRunText: new Map(),
  questions: new Map(), // local explanations for this window, indexed by run
  earlier: [],
  follow: true,
  expanded: false,
  hist: { open: false, query: "", archived: false, folded: new Set() },
  graph: null,
  busy: "",
  intentCard: null,
};

function hasNativePicker() {
  return Boolean(window.webkit?.messageHandlers?.native?.postMessage);
}

async function pickNativeFolder() {
  if (!hasNativePicker()) return null;
  try {
    return (await window.webkit.messageHandlers.native.postMessage({ command: "chooseFolder" })) || null;
  } catch {
    hint("The folder picker could not open. Try again.", true);
    return null;
  }
}

async function api(path, body) {
  const options = body === undefined ? {} : { method: "POST", headers: HEADERS, body: body === null ? undefined : JSON.stringify(body) };
  const response = await fetch(path, options);
  let data = {};
  try {
    data = await response.json();
  } catch {
    data = { error: `The app's server answered ${response.status}.` };
  }
  if (!response.ok) throw new Error(data.error || `The app's server answered ${response.status}.`);
  return data;
}

function keep(key, value) {
  try {
    if (value === undefined) return localStorage.getItem(`stage.${key}`) || "";
    localStorage.setItem(`stage.${key}`, value);
  } catch {
    /* private windows have no storage; the app works without it */
  }
  return value || "";
}

// ---------------------------------------------------------------- small pieces of the page

let hintTimer = 0;
function hint(text, bad = false, stay = 0) {
  const over = $("over");
  const old = over.querySelector(".st-hint");
  if (!text && old?.dataset.stays) return; // a notice outlasts the page that it appeared on
  old?.remove();
  if (!text) return;
  const el = document.createElement("div");
  el.className = `st-hint st-glass${bad ? " is-bad" : ""}`;
  el.style.cssText = "transform:translate(-50%,0);animation:st-pop .2s ease";
  el.textContent = text;
  el.setAttribute("role", bad ? "alert" : "status");
  over.appendChild(el);
  clearTimeout(hintTimer);
  if (stay) el.dataset.stays = "1";
  hintTimer = setTimeout(() => el.remove(), stay || (bad ? 9000 : 3200));
  el.addEventListener("click", () => el.remove());
}

let openPop = null;
const editingChecks = () => Boolean(openPop?.hasAttribute("data-dirty-checks"));
const canStart = () => !editingChecks() && canApprove(S, $("input").value);

// Invalidate the visible approval immediately, even before the next animation frame.
function updateApproval() {
  const ready = canStart();
  for (const button of root.querySelectorAll('[data-do="start"], [data-do="start-on-battery"], [data-do="enqueue"]')) {
    button.disabled = !ready || (button.dataset.do !== "enqueue" && button.dataset.revision !== S.draft.proposal.revision);
  }
  draw();
}

function closePop() {
  const refresh = editingChecks();
  if (openPop) openPop.remove();
  openPop = null;
  if (refresh) updateApproval();
}

// A small panel attached to the thing it is about. Returns the panel; buttons inside carry
// data-do and are handled by `handlers`.
function popover(anchor, html, handlers = {}, wide = false) {
  closePop();
  const el = document.createElement("div");
  el.className = `st-pop st-glass${wide ? " is-wide" : ""}`;
  el.innerHTML = html;
  $("over").appendChild(el);
  const box = root.getBoundingClientRect();
  const at = anchor.getBoundingClientRect();
  // The popover animates in at a reduced scale. Measure its full layout
  // size so the last action and toolbar stay reachable on small windows.
  const size = { width: el.offsetWidth, height: el.offsetHeight };
  let left = at.left - box.left + at.width / 2 - size.width / 2;
  left = Math.max(8, Math.min(box.width - size.width - 8, left));
  let top = at.bottom - box.top + 8;
  if (top + size.height > box.height - 8) top = Math.max(8, at.top - box.top - size.height - 8);
  el.style.left = `${left}px`;
  el.style.top = `${top}px`;
  el.addEventListener("click", (event) => {
    const button = event.target.closest("[data-do]");
    if (!button) return;
    const handler = handlers[button.dataset.do];
    if (handler && handler(button.dataset, button, el) !== "stay") closePop();
  });
  openPop = el;
  return el;
}

let previousFocus = null;
function closeSheet() {
  S.activeSheet = "";
  $("sheet").innerHTML = "";
  if (previousFocus?.isConnected) previousFocus.focus({ preventScroll: true });
  previousFocus = null;
}

function sheet(title, sub, body, { narrow = false, actions = "" } = {}) {
  if (!$("sheet").firstChild) previousFocus = document.activeElement;
  S.activeSheet = "";
  $("sheet").innerHTML = `<div class="st-sheetwrap" data-do="close-sheet"><div class="st-sheet${narrow ? " is-narrow" : ""}" role="dialog" aria-modal="true" aria-label="${esc(title)}">
    <div class="st-sh"><h3>${esc(title)}<small>${esc(sub)}</small></h3><span class="st-gap"></span>${actions}<button class="st-x" data-do="close-sheet" aria-label="Close">${ICON.x}</button></div>
    <div class="st-sb">${body}</div></div></div>`;
  $("sheet").querySelector(".st-sb input:not(:disabled), .st-sh .st-x")?.focus({ preventScroll: true });
}

function when(iso) {
  const then = Date.parse(iso || "");
  if (!then) return "";
  const minutes = (Date.now() - then) / 60000;
  if (minutes < 1) return "now";
  if (minutes < 60) return `${Math.round(minutes)} min`;
  if (minutes < 60 * 20) return `${Math.round(minutes / 60)} h`;
  const date = new Date(then);
  if (minutes < 60 * 24 * 6) return date.toLocaleDateString(undefined, { weekday: "short" });
  return date.toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

function summaryOf(name) {
  return S.runs.find((run) => run.name === name) || null;
}

function isLive() {
  if (S.room.kind !== "run") return false;
  const summary = summaryOf(S.room.name);
  if (S.run && S.run.end) return false;
  return summary ? summary.state === "running" : true; // just started: not in the list yet
}

function projectOf(path) {
  return S.projects.find((project) => project.path === path) || null;
}

// Models that can be used here: what the tools list, less any that a check found would not answer.
function readyModels() {
  const ready = new Set(S.providers.filter((provider) => provider.ready).map((provider) => provider.id));
  const failed = new Set(S.registry.models.filter((model) => model.check && !model.check.ok).map((model) => model.id));
  return S.models.filter((model) => listed(model) && ready.has(model.split(":")[0]) && !failed.has(model));
}

function defaultModel() {
  const ready = readyModels();
  return ready.find((id) => listed(id).default) || ready[0] || "";
}

function listed(model) {
  return S.registry.models.find((one) => one.id === model) || null;
}

// The efforts this model takes, as its own tool lists them.
function effortsOf(model) {
  const known = listed(model);
  const ids = known?.efforts || [];
  return EFFORTS.filter((effort) => ids.includes(effort.id));
}

// ---------------------------------------------------------------- a room for new work

function blankDraft(from = {}) {
  const explicitRepo = Object.prototype.hasOwnProperty.call(from, "repo");
  return {
    id: Math.random().toString(36).slice(2, 10),
    text: from.text || "",
    pendingText: "",
    editing: false,
    rechecked: "",
    turns: from.text ? [{text: from.text}] : [],
    repoCleared: false,
    checkSource: "",
    checkHead: "",
    teamSource: null,
    automatic: false,
    answer: Boolean(from.answer),
    continues: from.continues || "",
    earlier: from.earlier || [],
    repo: from.repo ?? keep("repo"),
    repoExplicit: explicitRepo && Boolean(from.repo),
    team: from.team || "solo",
    flow: null,
    models: from.models,
    roleSelections: {},
    agent: undefined,
    plan: undefined,
    review: undefined,
    lead: undefined,
    workers: undefined,
    layers: undefined,
    rounds: undefined,
    effort: from.effort || "",
    efforts: {}, // seat -> effort, for a seat that differs from the rest
    checks: undefined,
    untested: false,
    pendingLimits: null,
    proposal: null,
    error: "",
  };
}

function proposeBody(draft) {
  const body = { text: draft.text, repo: draft.repo, team: draft.team };
  if (draft.answer) {
    body.answer = true;
    body.cwd = draft.repo;
    delete body.repo;
    if (!draft.models?.length) body.models = defaultModel() ? [defaultModel()] : [];
    if (draft.continues) body.continue = draft.continues;
  }
  for (const key of ["models", "agent", "plan", "review", "lead", "workers", "layers", "rounds", "effort", "checks"]) {
    if (draft[key] !== undefined && draft[key] !== "") body[key] = draft[key];
  }
  if (draft.efforts && Object.keys(draft.efforts).length) body.efforts = draft.efforts;
  if (draft.plan === "") body.plan = "";
  if (Array.isArray(draft.review) && !draft.review.length) body.review = "";
  if (draft.untested) body.untested = true;
  return body;
}

let proposing = 0;
async function propose() {
  const draft = S.draft;
  const mine = (proposing += 1);
  // Never keep an earlier request launchable while an edit is being checked.
  if (draft.proposal) draft.proposal.ready = false;
  const project = projectOf(draft.repo);
  if (project?.exists && project.git === false && (draft.flow || !draft.answer)) {
    draft.checking = false;
    draft.proposal = null;
    draft.error = draft.flow || draft.text ? "This folder is read-only. Choose a Git project for changes or workflows." : "";
    draw();
    return;
  }
  draft.checking = true;
  draw();
  try {
    const flow = draft.flow;
    const proposal = flow
      ? flowProposal(
          await api("/api/flow/check", {
            spec: flow.spec,
            saved: flow.saved || "",
            builtin: Boolean(flow.builtin),
          }),
          readyModels(),
          flow.requireCheck,
        )
      : await api("/api/propose", proposeBody(draft));
    if (mine !== proposing || draft !== S.draft) return;
    if (!flow && proposal.request?.mode === "flow") {
      draft.checking = false;
      editFlow(proposal.request.spec, "engineering", "", { builtin: true });
      return;
    }
    // A validated graph on a newer commit can still contain obsolete defaults.
    if (draft.teamSource && (draft.repo !== draft.teamSource.repo || proposal.checkout_id !== draft.teamSource.checkout ||
        proposal.repo_head !== draft.teamSource.head || proposal.repo_branch !== draft.teamSource.branch)) {
      throw new Error("This project moved since the saved run. Start a new task to use the current checkout.");
    }
    // Re-use zero-call discovery, keep edits and limits, then validate any added gates.
    if (flow && draft.automatic === flow.mode && draft.checkHead && proposal.repo_head !== draft.checkHead) {
      const fresh = await api("/api/intent", {
        text: "Run the tests.", conversational: true, draft: { repo: draft.repo, repo_explicit: true },
      });
      if (mine !== proposing || draft !== S.draft) return;
      if (!fresh.checked?.repo_head || fresh.checked.repo_head !== proposal.repo_head) {
        throw new Error("The project changed. Check all required commands before approving.");
      }
      const extended = refreshProjectChecks(flow.spec, fresh.spec.nodes);
      draft.checkHead = proposal.repo_head;
      if (extended !== flow.spec) {
        flow.spec = extended;
        draft.checkSource = "Updated for the new commit";
        return checkDraft();
      }
    }
    draft.proposal = proposal;
    if (flow) flow.repairsNamed = Boolean(proposal.repairs_named);
    draft.error = "";
    draft.checking = false;
  } catch (error) {
    if (mine !== proposing || draft !== S.draft) return;
    draft.error = error.message;
    draft.proposal = null;
    draft.checking = false;
  }
  draw();
  return draft.proposal;
}

// Once the person changes one seat, every seat is theirs: take what the server worked out and
// hold it, so the next change moves only what was touched.
function explicit() {
  const draft = S.draft;
  const request = draft.proposal && draft.proposal.request;
  if (!request) return null;
  const list = (value) => String(value || "").split(",").map((item) => item.trim()).filter(Boolean);
  if (request.mode === "build") {
    if (draft.agent === undefined) draft.agent = list(request.agent);
    if (draft.plan === undefined) draft.plan = request.plan || "";
    if (draft.review === undefined) draft.review = list(request.review);
  } else if (request.mode === "swarm") {
    const [lead, workers] = request.models || [];
    if (draft.lead === undefined) draft.lead = lead || "";
    if (draft.workers === undefined) draft.workers = list(workers);
    if (draft.layers === undefined) draft.layers = request.layers;
  } else if (draft.models === undefined) {
    draft.models = String(request.agents || "").split(/\s+/).filter(Boolean);
  }
  return request;
}

function assign(slot, model) {
  if (slot.startsWith("live:")) {
    const seat = slot.slice(5);
    tell(seat, "model", model).then((sent) => sent && hint(`${person(model).name} takes over from the next round.`));
    return;
  }
  const draft = S.draft;
  const request = explicit();
  if (!request || !slot) return;
  const [what, where] = slot.split(":");
  if (what === "plan") draft.plan = model;
  else if (what === "review") {
    draft.review = model ? [model, ...draft.review.filter((item) => item !== model)] : [];
  } else if (what === "agent") {
    if (where === "new") draft.agent.push(model);
    else if (model) draft.agent[Number(where)] = model;
    else if (draft.agent.length > 1) draft.agent.splice(Number(where), 1);
  } else if (what === "ask") {
    if (where === "new") draft.models.push(model);
    else if (model) draft.models[Number(where)] = model;
    else if (draft.models.length > 1) draft.models.splice(Number(where), 1);
    draft.team = draft.models.length > 1 ? "pair" : "solo";
  } else if (what === "layer") {
    if (where === "0") draft.lead = model;
    else if (model && !draft.workers.includes(model)) draft.workers.push(model);
  }
  // Switching templates should carry deliberate choices, not Solo's empty seats.
  if (what === "agent") draft.roleSelections.agent = [...draft.agent];
  if (what === "plan" || what === "review") draft.roleSelections[what] = model || "";
  propose();
}

function arrange(style, confirmed = false) {
  const draft = S.draft;
  if (!settleLimits()) return;
  if (draft.flow && !confirmed) {
    sheet("Switch to Direct?", "Direct uses its own settings",
      `<p>The current workflow, limits and protected paths will stay in a separate draft. Check the new proposal before approving it. Direct has no dollar limit.</p>
        <div class="chat-actions"><button class="st-btn" data-do="close-sheet">Cancel</button>
          <button class="st-btn is-main" data-do="confirm-direct" data-style="${esc(style)}">Switch to Direct</button></div>`,
      {narrow:true});
    return;
  }
  draft.answer = false;
  draft.continues = "";
  draft.earlier = [];
  draft.automatic = false;
  Object.assign(draft, { team: style, roleSelections: {}, models: undefined, agent: undefined, plan: undefined, review: undefined, lead: undefined, workers: undefined, layers: undefined, flow: null, proposal: null });
  S.selected = "";
  stage.moved = false;
  propose();
}

function leaveRoom() {
  hint("");
  const text = $("input").value || S.pendingIntent || "";
  if (S.room.kind === "draft" && S.draft) {
    S.draft.pendingText = text;
    S.draft.card = S.intentCard;
  } else if (S.room.kind === "run") {
    if (text) S.pendingRunText.set(S.room.name, text);
    else S.pendingRunText.delete(S.room.name);
  }
  intentTicket++;
  S.resolving = false;
  S.pendingIntent = "";
  S.intentCard = null;
  S.expanded = false;
  S.hist.open = false;
  S.drawer = false;
  S.follow = true;
  S.selected = "";
  S.folded = new Set();
  stage.moved = false;
  closePop();
  clearStage();
}

function openDraft(from, id = "") {
  const existing = id && S.parked.get(id);
  leaveRoom();
  if ((from || existing) && S.draft && (S.draft.text || S.draft.pendingText || S.draft.flow || S.draft.turns.length)) {
    S.parked.set(S.draft.id, S.draft);
  }
  if (existing) {
    S.parked.delete(id);
    S.draft = existing;
  } else if (from || !S.draft) S.draft = blankDraft(from);
  history.replaceState(null, "", location.pathname);
  S.room = { kind: "draft" };
  S.run = null;
  S.intentCard = S.draft.card || null;
  $("input").value = S.draft.pendingText;
  if (S.draft.flow) checkDraft();
  else propose();
  paintSlash();
  draw();
  $("input").focus();
}

function clearStage() {
  for (const [, entry] of stage.elements) entry.el.remove();
  stage.elements.clear();
}

async function launchError(draft, proposal, error) {
  if (!/repository moved to a new commit|stale start request/i.test(error.message)) {
    return hint(error.message, true);
  }
  proposal.ready = false;
  draft.rechecked = "The proposal changed. Review it again before approving.";
  if (S.draft !== draft || draft.proposal !== proposal) return;
  const next = await (draft.flow ? checkDraft() : propose());
  if (!next || S.draft !== draft) return;
  if (next.repo_branch && proposal.repo_branch && proposal.repo_branch !== next.repo_branch) {
    draft.rechecked = `The checkout changed from ${proposal.repo_branch} to ${next.repo_branch}. Review the branch and checks before approving.`;
    refreshLists();
  } else if (next.repo_head && proposal.repo_head !== next.repo_head) {
    draft.rechecked = `The project moved from ${proposal.repo_head?.slice(0, 8) || "an uncommitted project"} to ${next.repo_head.slice(0, 8)}. Review the new starting point before approving.`;
    refreshLists();
  }
  if (S.advanced) hint(draft.rechecked, true);
  else draw();
}

async function findStartedRun(reply) {
  const deadline = Date.now() + 15000;
  while (Date.now() < deadline) {
    await refreshRuns();
    const found = startedRun(S.runs, reply);
    if (found) return found;
    await new Promise((resolve) => setTimeout(resolve, 350));
  }
  return null;
}

async function start(onBattery = false) {
  if (S.room.kind !== "draft") return;
  const draft = S.draft;
  if (draft.pendingLimits?.dirty) {
    hint("Apply or discard your pending Limits edits (or press Validate) before starting.", true);
    return;
  }
  if ($("input").value.trim()) {
    hint("Press Return to update the proposal before starting.", true);
    return;
  }
  const proposal = draft.proposal;
  if (!canStart()) return;
  const rev = proposal.revision;
  const requestBody = {
    ...proposal.request,
    ...(rev ? { revision: rev, launch_key: `${draft.id}:${rev}` } : {}),
    ...(proposal.repo_head ? { repo_head: proposal.repo_head } : {}),
    ...(onBattery ? { on_battery: true } : {}),
  };
  S.busy = "start";
  draw();
  try {
    const reply = await api("/api/start", requestBody);
    if (draft.repo) keep("repo", draft.repo);
    const found = await findStartedRun(reply);
    if (!found) {
      proposal.ready = false;
      draft.error = "Started. Watch history for this conversation before trying again.";
    } else {
      S.parked.delete(draft.id);
      if (draft === S.draft) {
        S.draft = null;
        if (S.room.kind === "draft") S.intentCard = null;
      }
    }
    if (found && S.room.kind === "draft" && !S.draft) openRun(found.name);
    else if (found) hint("Started. See History for the run.");
    else hint("Started. The conversation will appear in history when the first event is recorded.");
    refreshLists();
  } catch (error) {
    await launchError(draft, proposal, error);
  } finally {
    S.busy = "";
    draw();
  }
}

async function enqueue() {
  if (S.room.kind !== "draft") return;
  const draft = S.draft;
  if (draft.pendingLimits?.dirty) {
    hint("Apply or discard your pending Limits edits (or press Validate) before queueing.", true);
    return;
  }
  if ($("input").value.trim()) {
    hint("Press Return to update the proposal before queueing.", true);
    return;
  }
  const proposal = draft.proposal;
  if (!canStart()) return;
  const rev = proposal.revision;
  const requestBody = {
    ...proposal.request,
    ...(rev ? { revision: rev } : {}),
    ...(proposal.repo_head ? { repo_head: proposal.repo_head } : {}),
  };
  S.busy = "queue";
  draw();
  try {
    S.queue = await api("/api/queue", { action: "add", request: requestBody });
    if (draft.repo) keep("repo", draft.repo);
    S.parked.delete(draft.id);
    if (S.draft === draft) {
      draft.text = "";
      draft.turns = [];
      if (draft.flow?.spec) draft.flow.spec.task = "";
      if (S.room.kind === "draft") {
        S.intentCard = null;
        propose();
        showQueue();
      }
    }
  } catch (error) {
    await launchError(draft, proposal, error);
  } finally {
    S.busy = "";
    draw();
  }
}

function openRun(name) {
  leaveRoom();
  S.room = { kind: "run", name };
  S.run = createRun(name);
  S.offset = 0;
  S.said = [];
  S.earlier = [];
  S.stopAsked = false;
  S.pauseAsked = false;
  changeRequests.delete(name);
  S.changes.delete(name);
  $("input").value = S.pendingRunText.get(name) || "";
  paintSlash();
  history.replaceState(null, "", `#${encodeURIComponent(name)}`);
  draw();
  return pollEvents(true);
}

async function loadEarlier(run) {
  // Follow only the recorded ask chain, never adjacent runs or similarly named projects.
  let previous = run.meta.continues;
  const seen = new Set([run.name]);
  const earlier = [];
  while (previous && !seen.has(previous) && earlier.length < 12 && S.run === run) {
    if (summaryOf(previous)?.mode !== "ask") break;
    seen.add(previous);
    const parent = createRun(previous);
    let offset = 0;
    do {
      const data = await api(`/api/events?run=${encodeURIComponent(previous)}&offset=${offset}`);
      if (S.run !== run) return;
      feedAll(parent, data.events);
      if (!data.more || data.offset <= offset) break;
      offset = data.offset;
    } while (true);
    if (parent.mode !== "ask") break;
    earlier.unshift(parent);
    previous = parent.meta.continues;
  }
  if (S.run === run) {
    S.earlier = earlier;
    draw();
  }
}

async function readAnswer(run) {
  try {
    const file = await api(`/api/file?run=${encodeURIComponent(run.name)}&name=answer.md`);
    if (S.run === run) {
      run.answer = file.text;
      draw();
    }
  } catch {
    // A workflow that stopped early might have no answer.
  }
}

async function pollEvents(first = false) {
  const run = S.run;
  if (S.room.kind !== "run" || !run || run.polling) return;
  const name = run.name;
  run.polling = true;
  try {
    let more = true;
    while (more) {
      const data = await api(`/api/events?run=${encodeURIComponent(name)}&offset=${S.offset}`);
      if (S.run !== run) return;
      const changed = S.stopAsked !== data.stop_requested || S.pauseAsked !== Boolean(data.pause_requested);
      const opening = !run.meta;
      feedAll(run, data.events);
      if (opening && run.meta?.spec?.research) setView(false);
      if (S.activeSheet === "agent-logs" && data.events.length) refreshAgentLogs(run);
      if (opening) run.canPlan = Boolean(data.can_plan);
      run.hasAnswer = data.has_answer;
      if (opening && run.meta?.continues) loadEarlier(run).catch(() => {
        if (S.run === run) hint("An earlier turn could not be opened.", true);
      });
      more = data.more && data.offset > S.offset;
      S.offset = data.offset;
      S.stopAsked = data.stop_requested;
      S.pauseAsked = Boolean(data.pause_requested);
      if (data.events.length || first || changed) draw();
    }
    if (hears(run.mode)) await loadSaid(name);
    if (S.run !== run) return;
    const summary = summaryOf(name);
    if (run.end && hears(run.mode) && run.end.branch && !S.changes.has(name)) loadChange(name);
    if (run.end && !run.end.branch && run.hasAnswer && ["flow", "swarm"].includes(run.mode)) readAnswer(run);
    if (run.end && summary?.state === "running") {
      await refreshRuns();
      draw();
    }
  } catch (error) {
    if (first && S.run === run) hint(error.message, true);
  } finally {
    run.polling = false;
  }
}

// The kinds of run that have an inbox: they can be told things while they work.
function hears(mode) {
  return mode === "build" || mode === "flow";
}

async function loadSaid(name) {
  try {
    const data = await api(`/api/inbox?run=${encodeURIComponent(name)}`);
    if (S.room.kind !== "run" || S.room.name !== name) return;
    if (JSON.stringify(data.entries) !== JSON.stringify(S.said)) {
      S.said = data.entries || [];
      draw();
    }
  } catch {
    /* an older run has no inbox; nothing was said to it */
  }
}

// Say something to a build that is working. `to` is a builder (b1, b2, ...) or "all".
async function tell(to, kind, value) {
  if (S.room.kind !== "run") return false;
  const name = S.room.name;
  try {
    await api("/api/tell", { run: name, to, kind, value });
    await loadSaid(name);
    return true;
  } catch (error) {
    hint(error.message, true);
    return false;
  }
}

async function sendSteering(run, to, text) {
  // A note is bound to the run and seat selected when Send was pressed.
  const input = $("input");
  if (S.run !== run || !isLive() || S.stopAsked) {
    hint("This run can no longer receive guidance. Your message was kept.", true);
  } else if (await tell(to, "note", text)) return;
  const restore = (pending) => [text, pending].filter(Boolean).join("\n");
  if (S.room.kind === "run" && S.room.name === run.name) input.value = restore(input.value);
  else S.pendingRunText.set(run.name, restore(S.pendingRunText.get(run.name)));
  draw();
}

const changeRequests = new Map();
async function loadChange(name, branch = "") {
  const key = branch ? `${name} ${branch}` : name;
  const ticket = Symbol();
  changeRequests.set(key, ticket);
  let data;
  try {
    data = await api(`/api/diff?run=${encodeURIComponent(name)}${branch ? `&branch=${encodeURIComponent(branch)}` : ""}`);
  } catch (error) {
    data = { error: error.message };
  }
  if (changeRequests.get(key) !== ticket) return null;
  changeRequests.delete(key);
  S.changes.set(key, data);
  draw();
  return data;
}

let runsQuery = 0;
let runsApplied = 0;
async function refreshRuns() {
  const query = ++runsQuery;
  try {
    const [data, queue] = await Promise.all([api("/api/runs"), api("/api/queue")]);
    if (query < runsApplied) return;
    runsApplied = query;
    const old = S.room.kind === "run" ? summaryOf(S.room.name) : null;
    S.runs = data.runs || [];
    S.power = data.power || null;
    const news = S.runs.filter((run) => run.went_on && !S.told.has(run.name + run.went_on.time));
    for (const run of news) S.told.add(run.name + run.went_on.time);
    const said = news.filter((run) => Date.now() - Date.parse(run.went_on.time) < 600000)
      .map((run) => `${shortTitle(titleOf(run))}\n${run.went_on.message}`);
    if (said.length) hint(said.join("\n\n"), false, 15000);
    const current = old && summaryOf(old.name);
    if (current && S.run?.end && S.changes.get(current.name)?.finalizing &&
        !changeRequests.has(current.name)) loadChange(current.name);
    // A quick resume can also finish between polls in another window.
    if (current && old.state !== "running" && S.run?.end &&
        (current.state === "running" || current.modified !== old.modified || current.pid !== old.pid)) {
      openRun(old.name);
    }
    S.queue = queue || { held: false, worker: false, items: [] };
    if (S.activeSheet === "queue" && $("sheet").firstChild) showQueue(false);
    else if (S.activeSheet === "usage" && $("sheet").firstChild) showUsage(S.usageDays, false);
  } catch {
    /* the server is restarting; the next tick tries again */
  }
}

async function refreshLists() {
  try {
    const [projects, models] = await Promise.all([api("/api/projects"), api("/api/models")]);
    S.projects = projects.projects || [];
    S.providers = models.providers || [];
    S.registry = models.registry || S.registry;
    S.models = S.registry.models.map((model) => model.id);
    if (S.draft || S.run) draw();
  } catch {
    /* as above */
  }
}

// ---------------------------------------------------------------- composing a workflow

const MODES = ["Direct", "Engineering", "Parallel", "Swarm", "Continuous", "Custom"];
const projectModes = ["engineering", "parallel", "continuous"];

async function loadCatalog() {
  const data = await api("/api/workflows");
  S.workflows = data.workflows;
}

// "first" is where this plan begins in the history. A new plan can be put on top of an older one.
function editFlow(spec, mode, saved = "", { builtin = false, history = [], first = history.length } = {}) {
  const draft = S.draft;
  draft.text = spec.task || draft.text;
  draft.answer = false;
  draft.continues = "";
  draft.earlier = [];
  draft.repo = spec.repo || draft.repo || "";
  if (spec.repo) draft.repoExplicit = true;
  draft.flow = { spec, mode, saved, builtin, history, first, requireCheck: projectModes.includes(mode) || mode === "checks" };
  draft.pendingLimits = null;
  draft.proposal = null;
  S.selected = "";
  stage.moved = false;
  clearStage();
  checkDraft();
}

function checkDraft() {
  const draft = S.draft;
  const spec = draft.flow.spec;
  spec.task = draft.text;
  if (draft.repo) spec.repo = draft.repo;
  else delete spec.repo;
  const needsRepo = !draft.repo && (checksOnly(spec) || draft.flow.requireCheck && spec.nodes.some((node) => node.kind === "build"));
  const missing = spec.nodes.some((node) => node.kind === "check" && !node.command?.trim());
  if (!spec.nodes.length || needsRepo || missing) {
    proposing++;
    draft.proposal = null;
    draft.checking = false;
    draft.error = needsRepo ? "Choose a Git project to check this plan." :
      missing ? "Add a test command before you approve this change." : "Add a step to the workflow.";
    draw();
    return Promise.resolve(null);
  }
  return propose();
}

let sheetDiscovery = null;
let sheetTicket = 0;

function chooseMode(name) {
  const draft = S.draft;
  if (!settleLimits()) return;
  if (name === "direct") return arrange("solo");
  if (name === "custom") {
    draft.automatic = false;
    return editFlow({ name: "Custom", repo: draft.repo, nodes: [], edges: [], limits: {} }, name);
  }
  if (!projectModes.includes(name)) return prepareFlow(name);
  const title = MODES.find((item) => item.toLowerCase() === name);
  const projects = S.projects.filter((project) => project.exists !== false && project.git !== false);
  const rows = projects.map((project) => `<option value="${esc(project.path)}">${esc(project.name)}</option>`).join("");
  const lines = draft.flow ? draft.flow.spec.nodes.filter((step) => step.kind === "check" && step.command).map((step) => step.id + "=" + step.command) : draft.proposal?.checks?.lines || [];
  const browseBtn = hasNativePicker() ? '<button class="st-btn" type="button" data-do="browse-sheet-repo">Browse…</button>' : "";
  sheet(title, "Choose the project and its acceptance tests", `
    <label class="st-wfield">Git project<div class="st-wrow"><input class="st-field" name="repo" list="projects" value="${esc(draft.repo)}" placeholder="~/Projects/name" spellcheck="false">${browseBtn}</div></label>
    <datalist id="projects">${rows}</datalist>
    <label class="st-wfield">Checks · one name=command per line<textarea class="st-field is-code" name="checks" rows="4" spellcheck="false" placeholder="Discovered automatically, or enter tests=python3 -m unittest">${esc(lines.join("\n"))}</textarea></label>
    <p class="st-icap">Each command must exit 0. Work starts from the last commit. Inspect the steps and change any model before starting.${name === "continuous" ? " Continuous goes on for as long as repairs help, up to its time limit. Leave the charger in and the lid open." : ""}</p>
    <p class="st-bad" role="alert"></p><div class="st-prow"><button class="st-btn is-main" data-do="prepare" data-name="${name}">Show workflow</button></div>`, { narrow: true });
  const repo = $("sheet").querySelector("[name=repo]");
  const checks = $("sheet").querySelector("[name=checks]");
  const alertEl = $("sheet").querySelector("[role=alert]");
  let projectPath = repo.value.trim();
  let manualChecks = Boolean(lines.length);
  sheetTicket++;
  sheetDiscovery = null;
  checks.addEventListener("input", () => {
    manualChecks = Boolean(checks.value.trim());
    alertEl.textContent = "";
  });
  const discoverFor = (path) => {
    alertEl.textContent = "";
    const ticket = ++sheetTicket;
    if (!path) {
      if (!manualChecks) checks.value = "";
      sheetDiscovery = null;
      return;
    }
    sheetDiscovery = api("/api/propose", { repo: path, team: "solo" })
      .then((proposal) => {
        if (ticket !== sheetTicket || !repo.isConnected || repo.value.trim() !== path) return;
        if (!manualChecks || !checks.value.trim()) {
          checks.value = (proposal.checks?.lines || []).join("\n");
          alertEl.textContent = "";
        }
      })
      .catch(() => { /* Server prepare will validate and report honestly if needed. */ });
  };
  let debounce = 0;
  const discover = (immediate) => {
    clearTimeout(debounce);
    const path = repo.value.trim();
    if (path !== projectPath) {
      projectPath = path;
      sheetTicket++;
      sheetDiscovery = null;
      manualChecks = false;
      checks.value = "";
    }
    if (immediate) discoverFor(path);
    else debounce = setTimeout(() => { if (repo.isConnected) discoverFor(path); }, 180);
  };
  repo.addEventListener("input", () => discover(false));
  repo.addEventListener("change", () => discover(true));
  if (draft.repo && !lines.length) discoverFor(draft.repo);
}

async function prepareFlow(name, panel = null) {
  const draft = S.draft;
  if (!settleLimits()) return;
  const entry = S.workflows.find((item) => item.name === name);
  const repo = panel ? panel.querySelector("[name=repo]").value.trim() : entry?.needs_repo ? draft.repo : "";
  const body = { name, repo, text: $("input").value.trim() || draft.text };
  if (entry?.builtin && (entry.needs_repo || name === "swarm")) {
    Object.assign(body, { models: draft.models, available_models: readyModels() });
    if (entry.needs_repo) Object.assign(body, draft.roleSelections);
  }
  const showError = (message) => {
    if (panel) panel.querySelector("[role=alert]").textContent = message;
    else hint(message, true);
  };
  if (panel) {
    if (!repo) return showError("Choose or enter a Git project.");
    const ticket = sheetTicket;
    if (sheetDiscovery) await sheetDiscovery;
    if (!panel.isConnected || ticket !== sheetTicket || repo !== panel.querySelector("[name=repo]").value.trim()) return;
    const typedChecks = panel.querySelector("[name=checks]").value.split("\n").map((line) => line.trim()).filter(Boolean);
    if (typedChecks.some((line) => !/^[^=]+=.*\S/.test(line))) return showError("Give each test as name=command.");
    if (typedChecks.length) body.checks = typedChecks;
  }
  if (S.busy) return;
  S.busy = "prepare";
  draw();
  try {
    const checked = await api("/api/workflows/prepare", body);
    const { spec } = checked;
    if (draft !== S.draft || S.room.kind !== "draft" || (panel && !panel.isConnected)) return;
    if (panel) {
      const current = panel.querySelector("[name=checks]").value.split("\n").map((line) => line.trim()).filter(Boolean);
      if (repo !== panel.querySelector("[name=repo]").value.trim() || current.join("\n") !== (body.checks || []).join("\n")) {
        return showError("Project or checks changed. Review them and show the workflow again.");
      }
      closeSheet();
    }
    // Only a project chosen here may be carried into this room.
    if (!repo) delete spec.repo;
    const isBuiltin = Boolean(!entry || entry.builtin);
    $("input").value = "";
    draft.automatic = false;
    editFlow(spec, !isBuiltin ? "custom" : name, !isBuiltin ? name : "", { builtin: isBuiltin });
  } catch (error) {
    showError(error.message);
  } finally {
    S.busy = "";
    draw();
  }
}

async function workflowPicker(anchor) {
  try {
    await loadCatalog();
    if (S.room.kind !== "draft") return;
    const rows = S.workflows
      .map((item) => {
        const del = !item.builtin ? `<span class="st-x" data-do="remove-saved" data-name="${esc(item.name)}" title="Delete saved workflow" role="button" aria-label="Delete ${esc(item.name)}">${ICON.x}</span>` : "";
        return `<div class="st-wrow" style="margin-bottom:2px"><button class="st-opt" style="flex:1" data-do="load" data-name="${esc(item.name)}"><span><b>${esc(item.title)}</b><small>${item.builtin ? esc(item.about) : `Saved · ${plural(item.steps, "step")}`}</small></span></button>${del}</div>`;
      })
      .join("");
    popover(anchor, `<h4>Open workflow</h4>${rows}`, {
      load: ({ name }) => S.workflows.find((entry) => entry.name === name)?.builtin ? chooseMode(name) : prepareFlow(name),
      "remove-saved": ({ name }) => {
        api("/api/workflows", { action: "remove", name })
          .then((res) => {
            S.workflows = res.workflows;
            closePop();
            workflowPicker(anchor);
          })
          .catch((err) => hint(err.message, true));
        return "stay";
      },
    }, true);
  } catch (error) {
    hint(error.message, true);
  }
}

function saveFlow(anchor) {
  const { flow, proposal } = S.draft;
  if (!proposal || S.draft.checking) return;
  const el = popover(anchor, `<b>Save workflow</b><p>Keeps steps, commands and limits. Leaves out this task and project.</p>
    <label class="st-wfield">Name<input class="st-field" name="name" value="${esc(flow.saved)}" placeholder="my-workflow" spellcheck="false"></label>
    <p role="alert"></p><div class="st-prow"><button class="st-btn is-main" data-do="save">Save</button></div>`, {
    save: (_, button) => {
      const name = el.querySelector("[name=name]").value.trim();
      const status = el.querySelector("[role=alert]");
      if (!/^[a-z][a-z0-9-]{0,39}$/.test(name)) {
        status.textContent = "Use up to 40 lower-case letters, numbers and hyphens. Begin with a letter.";
        return "stay";
      }
      button.disabled = true;
      loadCatalog().then(async () => {
        if (!el.isConnected) return;
        if (S.workflows.some((item) => !item.builtin && item.name === name) && button.dataset.confirm !== name) {
          button.dataset.confirm = name;
          status.textContent = "A workflow with this name exists. Save again to replace it.";
          return;
        }
        const result = await api("/api/workflows", { name, spec: template(proposal.request.spec, name) });
        S.workflows = result.workflows;
        flow.saved = name;
        if (el.isConnected) closePop();
        hint(`Saved ${name}. Find it under Open.`);
        draw();
      }).catch((error) => { status.textContent = error.message; }).finally(() => { button.disabled = false; });
      return "stay";
    },
  }, true);
  el.querySelector("input").focus();
}

function readLimitsForm(el, hasProtect) {
  const values = {};
  let invalid = "";
  for (const key of Object.keys(LIMITS)) {
    const field = el.querySelector(`[name=${key}]`);
    if (field?.validity.badInput) invalid ||= key;
    if (field) values[key] = field.value;
  }
  return {
    values, invalid,
    context: el.querySelector("[name=context]")?.value || "selective",
    protect: hasProtect ? el.querySelector("[name=protect]")?.value || "" : null,
    overnight: Boolean(el.querySelector("[name=overnight]")?.checked),
    dirty: true,
  };
}

function applyPendingLimits(popEl = null) {
  const draft = S.draft;
  if (!draft?.flow) return { ok: true, applied: false };
  const spec = draft.flow.spec;
  const hasBuild = spec.nodes.some((step) => step.kind === "build");
  const pending = popEl ? readLimitsForm(popEl, hasBuild) : draft.pendingLimits;
  if (!pending) return { ok: true, applied: false };
  // An unfinished number can have an empty value. It must never silently
  // clear a spending cap when the popover is dismissed.
  if (pending.invalid) {
    popEl?.querySelector(`[name=${pending.invalid}]`)?.reportValidity();
    return {ok:false, error: `Finish entering ${LIMITS[pending.invalid][0].toLowerCase()} or discard the edit.`};
  }
  for (const key of Object.keys(LIMITS)) {
    const field = popEl?.querySelector(`[name=${key}]`);
    if (field && !field.reportValidity()) return { ok: false, error: `Invalid ${LIMITS[key][0].toLowerCase()}.` };
  }
  const result = commitPendingLimits(draft.flow, pending, hasBuild, S.selected);
  if (!result.ok) return result;
  draft.pendingLimits = null;
  return result;
}

// Escape closes a popover without discarding typed values. Keep those
// values attached to their original plan until applied or discarded.
function settleLimits() {
  const draft = S.draft;
  if (!draft?.pendingLimits?.dirty) return true;
  const result = applyPendingLimits();
  if (!result.ok || !draft.flow) {
    hint(result.error || "Open Limits to review your pending changes.", true);
    return false;
  }
  checkDraft();
  return true;
}

function limitsPopover(anchor, resume = false) {
  const run = S.room.name;
  const again = resume ? summaryOf(run)?.resume : null;
  const spec = resume ? S.run.meta.spec : S.draft.flow.spec;
  const baseLimits = formLimits(spec, resume ? spec.limits : S.draft.proposal?.request.spec.limits || spec.limits);
  const pending = !resume ? S.draft.pendingLimits : null;
  const shownLimits = pending
    ? Object.fromEntries(Object.keys(LIMITS).map((k) => [k, pending.invalid === k ? baseLimits[k] ?? "" : pending.values[k] ?? ""]))
    : baseLimits;
  const shownContext = pending ? pending.context : spec.context;
  const shownProtect = pending && pending.protect !== null ? pending.protect : (spec.protect || []).join("\n");
  const shownOvernight = pending ? pending.overnight : Boolean(spec.overnight);
  const nightRounds = countsRounds(spec, (resume ? S.run.meta.shape : S.draft.proposal?.shape)?.bounds);
  const hasBuild = !resume && spec.nodes.some((step) => step.kind === "build");
  const protect = hasBuild
    ? `<label class="st-wfield">Protect tracked files · one pattern per line<textarea class="st-field" name="protect" rows="2" spellcheck="false" placeholder="tests/*">${esc(shownProtect)}</textarea></label><p class="st-icap">Restore changes to these files before testing the build.</p>` : "";
  const extra = resume ? "<p>Leave blanks to keep the current limits. Supply new totals to extend a budget.</p>" :
    `${protect}<label class="st-wtick"><input type="checkbox" name="overnight"${shownOvernight ? " checked" : ""}> Overnight supervision</label><p>Leave the charger in and the lid open. On battery the run waits for the charger. After a restart it goes on when this app starts.</p>`;
  const discardBtn = !resume ? `<button class="st-btn" data-do="discard"${pending?.dirty ? "" : " hidden"}>Discard</button>` : "";
  const el = popover(anchor, `<b>${resume ? resumeLabel(again) : "Run limits"}</b>${again ? `<p>${esc(again.say)}</p>` : ""}${limitsHTML(shownLimits, resume, shownContext, checksOnly(spec), shownOvernight, !shownOvernight || nightRounds)}${extra}
    <p class="st-bad" data-el="limerr" role="alert"></p>
    <div class="st-prow"><button class="st-btn is-main" data-do="apply">${!resume ? "Apply" : again?.same && !again.limit ? "Recheck" : "Resume"}</button>${discardBtn}</div>`, {
    apply: () => {
      if (resume) {
        const next = {};
        for (const field of el.querySelectorAll("input[type=number]")) {
          if (!field.reportValidity()) return "stay";
          if (field.value) next[field.name] = field.name === "usd" ? field.value.trim() : field.valueAsNumber;
        }
        const low = limitToRaise(again, baseLimits, next);
        if (low) {
          el.querySelector("[data-el=limerr]").textContent = low.least ? `Enter at least ${low.least}.` : `Enter more than ${baseLimits[low.key]}.`;
          el.querySelector(`[name=${low.key}]`)?.focus();
          return "stay";
        }
        resumeRun(run, next);
        return null;
      }
      const res = applyPendingLimits(el);
      if (!res.ok) {
        el.querySelector("[data-el=limerr]").textContent = res.error;
        return "stay";
      }
      checkDraft();
      return null;
    },
    discard: () => {
      S.draft.pendingLimits = null;
      draw();
      return null;
    },
  }, true);
  el.dataset.pop = resume ? "resume" : "limits";
  if (!resume) {
    const syncPending = (event) => {
      const cycles = el.querySelector("[name=cycles]");
      if (cycles && event.type === "change" && event.target.name === "overnight") {
        const overnight = event.target.checked;
        cycles.value = switchCycles(S.draft.flow, cycles.value, String(baseLimits.cycles ?? ""), overnight);
        cycles.placeholder = cyclesHint(overnight);
        el.querySelector("[name=rounds]").parentElement.hidden = overnight && !nightRounds;
        // The form can be a row longer now. Its buttons have to stay in the window.
        el.style.top = `${Math.max(8, Math.min(el.offsetTop, root.clientHeight - el.offsetHeight - 8))}px`;
      }
      S.draft.pendingLimits = readLimitsForm(el, hasBuild);
      const disc = el.querySelector("[data-do=discard]");
      if (disc) disc.hidden = false;
      el.querySelector("[data-el=limerr]").textContent = "";
      draw();
    };
    el.addEventListener("input", syncPending);
    el.addEventListener("change", syncPending);
  }
}

async function resumeRun(name, limits) {
  if (S.busy) return;
  S.busy = "resume";
  draw();
  try {
    await api(`/api/resume?run=${encodeURIComponent(name)}`, { limits });
    S.changes.delete(name);
    await refreshRuns();
    if (S.room.name === name) openRun(name);
  } catch (error) {
    hint(error.message, true);
  } finally {
    S.busy = "";
    draw();
  }
}

async function showContext(repo) {
  try {
    const { records } = await api(`/api/context?repo=${encodeURIComponent(repo)}`);
    const body = records.map((item) => `<div class="st-il">${esc(item.kind)} · ${esc(item.title)}</div><div class="st-prose">${esc(item.body)}</div><p class="st-icap">${esc(item.source)}</p>`).join("");
    sheet("Shared project context", `${repo} · up to 100 recent records`, body || "No shared records yet.", { narrow: true });
  } catch (error) {
    hint(error.message, true);
  }
}

function showSummary() {
  const { facts, independent, summary } = S.run.end;
  const reviews = Object.entries(independent || {}).map(([id, separate]) =>
    `<div class="st-kv"><span>${esc(id)}</span><b>${separate ? "Different provider" : "Second look by a builder’s provider"}</b></div>`).join("");
  const gates = Object.entries(S.run.end.gates || {}).map(([id, state]) =>
    `<div class="st-kv"><span>${esc(id)}</span><b>${esc(state)}</b></div>`).join("");
  const { chars, repeated, deliveries } = contextUsage(S.run.steps);
  const records = deliveries.map(({ step, visit, lane, ids, of }) =>
    `<div class="st-kv"><span>${esc([lane, step].filter(Boolean).join(" / "))} · ${visit}</span><b>${ids.length} of ${of}</b></div><p class="st-icap">${esc(ids.join(", "))}</p>`).join("");
  const stamp = S.run.implementation;
  const code = stamp ? ` · ${stamp.commit}${stamp.dirty ? " + changes" : ""}` : "";
  sheet("Workflow summary", S.room.name + code,
    `<div class="st-prose">${esc(facts.join("\n"))}</div>
      ${gates ? '<div class="st-il">Gate results</div>' + gates : ""}
      ${reviews ? '<div class="st-il">Reviewers</div>' + reviews : ""}
      ${records ? `<div class="st-il">Shared project records</div><p class="st-icap">${chars} characters prepared for these steps, including ${repeated} repeated characters. Counts exclude retries and tool lookups.</p>${records}` : ""}
      ${summary ? `<div class="st-il">Agent summary</div><div class="st-prose">${esc(summary)}</div>` : ""}`, { narrow: true });
}

async function pauseRun() {
  const run = S.run;
  if (!run || !summaryOf(run.name)?.can_pause || S.pauseAsked || S.stopAsked) return;
  try {
    await api(`/api/pause?run=${encodeURIComponent(run.name)}`, null);
    if (S.run === run) {
      S.pauseAsked = true;
      draw();
    }
  } catch (error) {
    hint(error.message, true);
  }
}

async function stopRun() {
  const run = S.run;
  if (S.room.kind !== "run") return;
  try {
    await api(`/api/stop?run=${encodeURIComponent(S.room.name)}`, null);
    if (S.run !== run) return;
    S.stopAsked = true;
    if (run.meta?.spec?.research) hint("Stopping the session. Published entries stay in history.");
    else if (run.mode === "build" || run.mode === "flow") hint("Stopping. Any commits stay on the run’s branch.");
  } catch (error) {
    hint(error.message, true);
  }
  draw();
}

function stopTake(anchor, takeId) {
  const take = findNode(S.graph, takeId);
  const name = take ? take.title : "this take";
  popover(anchor, `<b>Stop ${esc(name)}?</b><p>Its agent stops where it is. The other takes carry on, and what it had committed stays on its branch.</p><div class="st-prow"><button class="st-btn is-stop" data-do="yes">Stop ${esc(name)}</button><button class="st-btn" data-do="no">Carry on</button></div>`, {
    yes: () => {
      tell(takeId, "stop", "");
    },
    no: () => null,
  });
}

async function keepResult(name = S.room.name, revision = S.changes.get(name)?.revision, approved = false) {
  if (S.busy) return;
  if (!S.run || name !== S.room.name || !revision || revision !== S.run.end?.revision ||
      !canAccept(S.run, S.changes.get(name))) {
    hint("Open the verified change again before accepting it.", true);
    return;
  }
  const paths = S.changes.get(name).paths;
  if (!paths?.length) return hint("Reopen the change to check its file list.", true);
  if (!approved) {
    sheet("Approve scope and accept?", revision.slice(0, 8),
      `<p>Confirm every change belongs to your request. This applies the commit locally.</p>
       <pre class="st-prose">${esc(paths.map(path => JSON.stringify(path)).join("\n"))}</pre>
       <div class="st-sp"><button class="st-btn is-main" data-do="approve-scope" data-run="${esc(name)}" data-revision="${esc(revision)}">Approve files and accept</button></div>`,
      { narrow: true });
    return;
  }
  S.busy = "accept";
  draw();
  try {
    await api(`/api/accept?run=${encodeURIComponent(name)}`, { revision, paths });
    if (S.room.name === name) {
      closeSheet();
      if (S.advanced) hint("Changes accepted locally. Nothing was pushed.");
    }
    refreshLists();
  } catch (error) {
    hint(error.message, true);
  } finally {
    await loadChange(name);
    S.busy = "";
    draw();
  }
}

// ---------------------------------------------------------------- painting

// Painting waits for the next frame so that many changes make one picture. A window that is
// hidden gets no frames, so a timer stands behind it: the stage is never left stale.
let scheduled = false;
function draw() {
  if (scheduled) return;
  scheduled = true;
  const run = () => {
    if (!scheduled) return;
    scheduled = false;
    paint();
  };
  requestAnimationFrame(run);
  setTimeout(run, 120);
}

function statLine(stat) {
  const last = String(stat || "").trim().split("\n").pop() || "";
  const files = last.match(/(\d+) files? changed/);
  if (!files) return "";
  const added = last.match(/(\d+) insertions?/);
  const removed = last.match(/(\d+) deletions?/);
  return `${plural(Number(files[1]), "file")} changed, +${added ? added[1] : 0} −${removed ? removed[1] : 0}`;
}

function draftNotes(draft) {
  const notes = [];
  const proposal = draft.proposal;
  const project = projectOf(draft.repo);
  if (draft.flow && proposal) {
    for (const c of proposal.conflicts || []) {
      notes.push({
        id: `note.conflict.${c.step}`,
        kind: "note",
        icon: "warn",
        warm: true,
        title: `Conflict in ${c.step}`,
        text: `"${c.text}" conflicts with this task.`,
        actions: [
          { act: "clear-role", step: c.step, label: "Remove", main: true },
          { act: "edit-role", step: c.step, label: "Edit" },
        ],
      });
    }
    for (const a of proposal.ambiguous_roles || []) {
      notes.push({
        id: `note.ambig.${a.step}`,
        kind: "note",
        icon: "warn",
        warm: true,
        title: `Saved role in ${a.step}`,
        text: `"${a.text}" — retain, edit or remove?`,
        actions: [
          { act: "retain-role", step: a.step, label: "Retain", main: true },
          { act: "edit-role", step: a.step, label: "Edit" },
          { act: "clear-role", step: a.step, label: "Remove" },
        ],
      });
    }
  }
  if (!draft.repo || !proposal) return notes;
  // Only what the person should know before starting stands on the stage. The rest is one
  // click away: the tests card says what must pass, and its inspector changes it.
  if (project && project.changes) {
    notes.push({ id: "note.project", kind: "note", icon: "branch", title: `${plural(project.changes, "uncommitted change")} in ${project.name}`, text: "They are left out: the work starts from the last commit." });
  }
  if (proposal.branch_notice) {
    notes.push({ id: "note.branch", kind: "note", icon: "branch", warm: true, title: "Check the branch", text: proposal.branch_notice });
  }
  const battery = batteryNote(proposal.request?.spec, S.power);
  if (battery) {
    notes.push({ id: "note.battery", kind: "note", icon: "warn", warm: true, title: "On battery", text: battery });
  }
  if (proposal.no_planner) {
    notes.push({ id: "note.planner", kind: "note", icon: "warn", title: "No planner", text: proposal.no_planner });
  }
  if (draft.flow) return notes;
  const checks = proposal.checks || { lines: [] };
  if (checks.lines.length) {
    // Nothing to say: the tests card shows them.
  } else if (checks.untested) {
    notes.push({ id: "note.checks", kind: "note", icon: "warn", warm: true, title: "Nothing is tested", text: "You can inspect the reviewed branch. Keep requires a passing test command.", actions: [{ act: "checks", label: "Give a test command" }] });
  } else {
    notes.push({ id: "note.checks", kind: "note", icon: "warn", warm: true, title: "No test command found", text: "Give a command to enable Keep. Review only leaves a branch for inspection.", actions: [{ act: "checks", label: "Give a command", main: true }, { act: "untested", label: "Review only" }] });
  }
  return notes;
}

function paint(options = {}) {
  const room = S.room;
  if (room.kind === "draft" && !S.draft) return; // Lists can still be loading on resize.
  let graph;
  let context;
  if (room.kind === "draft") {
    const draft = S.draft;
    graph = draft.flow ? composerGraph(draft.flow.spec, draft.proposal?.shape) : draft.proposal ? graphOf(draftRun(draft.proposal)) : { mode: "", state: "empty", columns: [], links: [], seats: [], totals: {} };
    // The project's own facts stand under the request: what the work starts from.
    const notes = draftNotes(draft);
    if (notes.length && graph.columns.length) graph.columns[0].push(...notes);
    context = { draft: true, folded: S.folded, density: S.density };
  } else {
    const live = isLive();
    graph = graphOf(S.run, live, S.said);
    const change = S.changes.get(room.name);
    const takes = graph.columns.flat().filter((node) => node.kind === "group" && node.type === "take").length;
    context = { draft: false, live, takes, folded: S.folded, density: S.density, kept: currentChange(S.run, change) && change.kept, canAccept: canAccept(S.run, change), run: room.name, revision: change?.revision, stat: change ? statLine(change.stat) : "" };
  }
  S.graph = graph;
  // What frames the stage is settled first, so the picture is fitted to the room it really has.
  const node = findNode(graph, S.selected);
  if (!node && S.selected && S.run?.shared?.length) S.selected = "";
  const inspecting = S.advanced && Boolean(node) && ["seat", "group", "tests", "step"].includes(node.kind);
  const overlay = S.advanced || window.innerWidth <= 760;
  S.strip = overlay ? S.drawer : S.stripWish !== "off";
  root.classList.toggle("no-strip", !S.strip);
  root.classList.toggle("overlay-nav", overlay);
  root.classList.toggle("has-ins", inspecting);
  root.classList.toggle("in-chat", !S.advanced);
  root.classList.toggle("in-advanced", S.advanced);
  $("sidebar").hidden = !S.strip;
  $("sidebtn").hidden = S.strip && !overlay;
  $("scrim").hidden = !overlay || !S.strip;
  $("thread").hidden = S.advanced;
  $("surface").hidden = !S.advanced;
  $("zoom").hidden = !S.advanced;
  $("ins").hidden = !inspecting;
  $("view").hidden = Boolean(S.room.kind === "run" && S.run.meta?.spec?.research);
  $("view").setAttribute("aria-pressed", String(S.advanced));
  updateHTML($("view"), S.advanced ? ICON.chat + "Conversation" : ICON.controls + "Advanced");
  paintBar(graph);
  paintStrip();
  paintHistory();
  paintDock(graph);
  if (S.advanced) {
    const frame = `${inspecting}|${$("dock").offsetHeight}|${$("tools").offsetHeight}`;
    stage.setGraph(graph, { ...context, refit: frame !== S.frame, keepView: Boolean(options.keepView) });
    S.frame = frame;
    stage.select(S.selected);
    if (inspecting && !options.keepView) stage.reveal(S.selected);
    paintWelcome(graph);
    if (inspecting) paintInspector(graph, node);
  } else {
    $("welcome").hidden = true;
    paintConversation(graph);
  }
}

// Preserve the selected text, scroll and keyboard focus on unchanged polls.
const rendered = new WeakMap();
function updateHTML(el, html) {
  if (rendered.get(el) === html) return;
  const focused = el.contains(document.activeElement) ? document.activeElement : null;
  const actions = [...el.querySelectorAll("[data-do]")];
  const at = actions.indexOf(focused);
  const open = new Set([...el.querySelectorAll("details[open]")].map((detail) =>
    [detail.closest("[data-event]")?.dataset.event, detail.querySelector("summary")?.textContent].join("|")));
  el.innerHTML = html;
  rendered.set(el, html);
  if (open.size) {
    for (const detail of el.querySelectorAll("details")) {
      const key = [detail.closest("[data-event]")?.dataset.event, detail.querySelector("summary")?.textContent].join("|");
      if (open.has(key)) detail.open = true;
    }
  }
  if (at >= 0) {
    const next = el.querySelectorAll("[data-do]")[at];
    if (next?.dataset.do === focused.dataset.do && next.dataset.name === focused.dataset.name) next.focus({ preventScroll: true });
  }
}

function setView(advanced) {
  if (advanced && S.room.kind === "run" && S.run.meta?.spec?.research) return;
  if (S.advanced === advanced) return;
  hint("");
  S.advanced = advanced;
  S.selected = "";
  S.drawer = false;
  S.hist.open = false;
  S.frame = "";
  stage.moved = false;
  closePop();
  draw();
}

function earlierHTML(earlier, run) {
  const older = (earlier[0] || run)?.meta?.continues;
  const link = older && summaryOf(older) ? `<button class="chat-link" data-do="open-run" data-name="${esc(older)}">Open earlier messages</button>` : "";
  return link + earlier.map((r) => promptHTML(r.meta.question) + askHTML(r)).join("");
}

function messagesHTML(turns, all = false) {
  return turns.map((turn, i) => {
    const old = all || i < turns.length - 1 || !S.intentCard;
    const answer = old && turn.answer ? stageLabel(turn.source === "proposal" ? "Current proposal" : turn.evidence ? "From the run log" : "Stage") + `<p class="chat-evidence">${esc(turn.answer)}</p>` : "";
    return promptHTML(turn.text) + answer;
  }).join("");
}

function paintConversation(graph) {
  const draft = S.room.kind === "draft" ? S.draft : null;
  const input = $("input").value.trim();
  const blank = draft && !draft.text && !draft.flow && !draft.turns.length && !S.intentCard && !S.resolving;
  const log = $("log");
  log.classList.toggle("is-blank", Boolean(blank));
  let html = "";
  let status = "";
  if (draft) {
    const project = projectOf(draft.repo);
    if (blank) html = welcomeHTML(draft, project);
    else {
      const local = S.intentCard?.kind === "conversation" &&
        draft.turns.at(-1)?.text === S.intentCard.question;
      html = earlierHTML(draft.earlier) + messagesHTML(local ? draft.turns.slice(0, -1) : draft.turns, local);
      if (draft.text && !draft.turns.length) html += promptHTML(draft.text);
      if (draft.text || draft.flow) {
        const ready = canStart();
        html += proposalHTML(draft, project, { ready, input, busy: S.busy, resolving: S.resolving, power: S.power });
        status = ready ? "Proposal ready for approval." : draft.error || draft.proposal?.problems?.[0] || "";
      }
      if (local) html += promptHTML(S.intentCard.question);
    }
  } else {
    const run = S.run;
    const summary = summaryOf(run.name);
    const live = isLive();
    if (!run.meta) html = '<p class="chat-meta">Opening conversation…</p>';
    else if (run.meta.spec?.research) {
      status = live ? S.stopAsked ? "Stopping…" : S.pauseAsked ? "Pausing after this turn…" : "Observing"
        : run.end?.paused ? "Paused" : run.end?.state === "unverified" ? "Session complete" : summary ? stateLabel(summary) : "Session ended";
      html = researchHTML(run, status, live);
    }
    else {
      html = earlierHTML(S.earlier, run) + promptHTML(graph.task);
      if (run.meta.spec?.limits) html += `<div class="chat-meta">${esc(limitSummary(run.meta.spec.limits))}</div>`;
      if (run.mode === "ask") html += askHTML(run, live);
      html += timelineHTML(run, S.said, live);
      if (live) {
        const update = S.stopAsked ? "Stopping active work…" : S.pauseAsked ?
          "Pausing after active steps finish…" : run.waiting ? waitLabel(run.waiting) : graph.totals.working ? `${plural(graph.totals.working,"agent")} working` : "Working…";
        status = update;
        html += `<p class="chat-meta">${esc(update)} · ${esc(usageLabel(run, graph.totals, true))}</p>`;
      } else {
        html += resultHTML(run, summary, S.changes.get(run.name), graph.totals, S.busy, run.answer);
        status = run.end?.paused ? "Paused" : summary && stateLabel(summary);
      }
      html += messagesHTML(S.questions.get(run.name) || []);
    }
  }
  if (S.resolving && S.pendingIntent) {
    html += promptHTML(S.pendingIntent);
    html += '<p class="chat-meta">Checking your request locally…</p>';
  }
  if (S.intentCard) status = S.intentCard.question || S.intentCard.summary || status;
  updateHTML($("turns"), html);
  if ($("status").textContent !== status) $("status").textContent = status || "";
  if (S.follow) $("thread").scrollTop = $("thread").scrollHeight;
  updateFollow();
}

function updateFollow() {
  if (S.advanced) return;
  const thread = $("thread");
  S.follow = thread.scrollHeight - thread.clientHeight - thread.scrollTop < 52;
  $("latest").hidden = S.follow;
}

function paintWelcome(graph) {
  const el = $("welcome");
  const draft = S.draft;
  if (S.room.kind === "draft" && draft.flow) {
    el.hidden = Boolean(draft.flow.spec.nodes.length);
    if (!el.hidden) el.innerHTML = "<div><h1>Custom workflow</h1><p>Add your first step or open a saved workflow.</p></div>";
    return;
  }
  const show = S.room.kind === "draft" && draft && !draft.proposal && draft.error;
  el.hidden = !show;
  if (show) el.innerHTML = `<div>${avatar("you", 44)}<h1>Nobody is ready yet</h1><p>${esc(draft.error)}</p></div>`;
  else if (S.room.kind === "run" && graph.state === "empty") {
    el.hidden = false;
    el.innerHTML = "<div><p>Opening…</p></div>";
  }
}

function shortTitle(text) {
  const whole = String(text || "").replace(/\s+/g, " ").trim();
  let out = "";
  for (const word of whole.split(" ")) {
    if (`${out} ${word}`.trim().length > 38) break;
    out = `${out} ${word}`.trim();
  }
  out = out || whole.slice(0, 38);
  return out.length < whole.length ? `${out.replace(/[,.;:(]$/, "")}…` : out;
}

function paintBar(graph) {
  const t1 = $("t1");
  const t2 = $("t2");
  const read = $("read");
  const actions = $("actions");
  updateHTML($("lead"), S.strip ? "" : `<button class="st-ib" data-do="new" title="New conversation" aria-label="New conversation">${ICON.compose}</button>`);
  $("tools").hidden = !S.advanced || S.room.kind !== "draft";
  const more = `<button class="st-ib" data-do="more" title="More" aria-label="More">${ICON.more}</button>`;
  if (!S.advanced && S.room.kind === "draft") {
    const draft = S.draft;
    t1.textContent = draft.text ? shortTitle(draft.text) : "New conversation";
    t2.textContent = draft.repo ? projectName(projectOf(draft.repo), draft.repo) : "";
    read.textContent = "";
    updateHTML($("actions"), more);
    return;
  }
  const qInfo = summarizeQueue(S.queue);
  const queuePill = qInfo.active > 0 || qInfo.held
    ? `<button class="st-btn${qInfo.held ? " is-warn" : ""}" data-do="open-queue" title="${esc(qInfo.status)}">Queue · ${qInfo.held ? "held" : qInfo.active}</button>`
    : "";
  if (S.room.kind === "draft") {
    const draft = S.draft;
    const project = projectOf(draft.repo);
    const proposal = draft.proposal;
    t1.textContent = draft.flow ? draft.flow.saved || draft.flow.spec.name : "Direct";
    t2.innerHTML = `<button data-do="project">${ICON.folder}${esc(draft.repo ? (project ? project.name : draft.repo.split("/").pop()) : "No project: just answer")}${ICON.chevron}</button>`;
    read.innerHTML = proposal ? `up to <b>${proposal.calls}</b> ${draft.flow ? "" : "model "}${proposal.calls === 1 ? "call" : "calls"}` : "";
    const pendingLim = Boolean(draft.pendingLimits?.dirty);
    const ready = canStart();
    const canUndo = Boolean(draft.flow?.history?.length);
    const edit = draft.flow ? `<button class="st-btn" data-do="add-step">${ICON.plus} Add step</button>
      ${canUndo ? '<button class="st-btn" data-do="undo-flow" title="Undo last graph edit">Undo</button>' : ""}
      <button class="st-btn${pendingLim ? " is-warn" : ""}" data-do="limits">${draft.flow.spec.overnight ? "Overnight · " : ""}Limits${pendingLim ? " • pending" : ""}</button>
      <button class="st-btn" data-do="validate">Validate</button>
      <button class="st-btn" data-do="save-flow"${!proposal || draft.checking || pendingLim ? " disabled" : ""}>Save</button>` : "";
    const queueBtn = `<button class="st-btn" data-do="enqueue" title="Run after queued work"${ready && !S.busy ? "" : " disabled"}>${S.busy === "queue" ? "Queueing…" : "Add to queue"}</button>`;
    updateHTML($("tools"), `${edit}<button class="st-btn" data-do="load-flow">Open</button>${queueBtn}`);
    const anyway = batteryNote(proposal?.request?.spec, S.power) ? `<button class="st-btn" data-revision="${esc(proposal.revision)}" data-do="start-on-battery"${ready ? "" : " disabled"}>Start on battery</button>` : "";
    updateHTML(actions, `${queuePill}${more}${anyway}<button class="st-btn is-main is-big st-main" data-revision="${esc(proposal?.revision)}" data-do="start"${ready ? "" : " disabled"}>${S.busy === "start" ? "Starting…" : "Start"}</button>`);
    return;
  }
  const summary = summaryOf(S.room.name);
  const live = isLive();
  const totals = graph.totals || {};
  const whole = (summary && titleOf(summary)) || graph.task?.split("\n")[0] || "Opening…";
  const shown = summary && summary.label ? summary.label : shortTitle(whole);
  t1.innerHTML = summary ? `<button data-do="rename-open" title="${esc(whole)} (click to rename)">${esc(shown)}</button>` : esc(shown);
  const where = summary?.project?.path ? projectName(projectOf(summary.project.path), summary.project.path) : "";
  const state = live ? S.stopAsked ? "Stopping…" : S.pauseAsked ? "Pausing…" : S.run.waiting ? waitLabel(S.run.waiting) : "Working"
    : S.run.end?.paused ? "Paused" : summary ? stateLabel(summary) : "";
  t2.textContent = (live && S.run.waiting ? [state, where] : [where, state]).filter(Boolean).join(" · ");
  read.textContent = S.advanced && totals.calls ? usageLabel(S.run, totals, isLive()) : "";
  let main = "";
  if (live) {
    if (summary?.can_pause || S.pauseAsked) main += `<button class="st-btn" data-do="pause" title="Finish active workflow steps and pause at a checkpoint"${S.pauseAsked || S.stopAsked ? " disabled" : ""}>${ICON.pause}${S.pauseAsked ? "Pausing…" : "Pause"}</button>`;
    main += `<button class="st-btn is-stop" data-do="stop"${S.stopAsked ? " disabled" : ""}>${ICON.stop} Stop</button>`;
  } else if (summary?.resumable && graph.mode === "flow" && S.run.meta?.spec) {
    const label = S.busy === "resume" ? "Resuming…" : resumeLabel(summary.resume);
    main = `<button class="st-btn${label === "Recheck" ? "" : " is-main"}" data-do="resume"${S.busy || S.resolving ? " disabled" : ""}>${label}</button>`;
  } else if (S.advanced) main = '<button class="st-btn" data-do="again">Ask again</button>';
  if (S.advanced && graph.mode === "flow" && S.run.end?.facts?.length) main = '<button class="st-btn" data-do="summary">Summary</button>' + main;
  const logs = S.run.logs.size && !S.run.meta?.spec?.research ?
    `<button class="st-btn agent-open" data-do="agent-logs" title="Agent logs" aria-label="Agent logs">${ICON.everyone}<span>Agent logs</span></button>` : "";
  updateHTML(actions, `${S.advanced ? queuePill : ""}${logs}${more}${main}`);
}

function faces(run, limit = 4, size = 22) {
  const out = [];
  const seen = new Set();
  for (const model of run.models || []) {
    const who = person(model);
    if (seen.has(who.name) || out.length >= limit) continue;
    seen.add(who.name);
    out.push(avatar(who, out.length ? size - 2 : size));
  }
  return out.join("") || avatar(person(""), size);
}

function paintStrip() {
  const selectedRepo = S.room.kind === "draft" ? S.draft.repo : summaryOf(S.room.name)?.project?.path;
  updateHTML($("piles"), sidebarHTML({ ...S, selectedRepo }, when));
  const info = summarizeQueue(S.queue);
  const badge = info.held ? " · held" : info.active ? ` · ${info.active}` : "";
  updateHTML($("footer"), `<button class="chat-nav" data-do="open-queue" title="${esc(info.status)}">${ICON.queue}Queue${badge}</button>
    <button class="chat-nav" data-do="open-usage">${ICON.usage}Usage</button>
    <button class="chat-nav" data-do="open-evals">${ICON.flask}Evals</button>`);
  $("histbtn").setAttribute("aria-expanded", String(S.hist.open));
}

// ---------------------------------------------------------------- history

function bucket(run) {
  const then = Date.parse(run.started || "");
  if (!then) return "Earlier";
  const start = new Date();
  start.setHours(0, 0, 0, 0);
  const days = Math.floor((start.getTime() - then) / 86400000) + 1;
  return days <= 0 ? "Today" : days === 1 ? "Yesterday" : days < 7 ? "This week" : "Earlier";
}

function paintHistory() {
  const el = $("hist");
  el.hidden = !S.hist.open;
  if (!S.hist.open) return;
  if (!el.firstChild) {
    el.innerHTML = `<div class="st-hh"><b>History</b><button class="st-x" data-do="history" aria-label="Close">${ICON.x}</button></div>
      <label class="st-hsearch">${ICON.search}<input type="text" data-el="hsearch" placeholder="Search by words, project, group or model" spellcheck="false"></label>
      <div class="st-hlist" data-el="hlist"></div><div class="st-hf" data-el="hfoot"></div>`;
    $("hsearch").addEventListener("input", (event) => {
      S.hist.query = event.target.value;
      paintHistory();
    });
    setTimeout(() => $("hsearch").focus(), 60);
  }
  const query = S.hist.query.trim().toLowerCase();
  const away = S.runs.filter((run) => run.archived).length;
  const pool = S.runs.filter((run) => (S.hist.archived ? run.archived : !run.archived));
  const words = (run) => [titleOf(run), run.title, run.group, run.project ? run.project.name : "", run.project?.path?.split("/").at(-1), ...(run.models || []).map((model) => person(model).name)].join(" ").toLowerCase();
  const found = pool.filter((run) => !query || query.split(/\s+/).every((word) => words(run).includes(word)));
  const sections = new Map();
  for (const run of found) if (run.group) sections.set(run.group, [...(sections.get(run.group) || []), run]);
  const named = [...sections.keys()].sort((a, b) => a.localeCompare(b));
  for (const name of ["Today", "Yesterday", "This week", "Earlier"]) {
    const rows = found.filter((run) => !run.group && bucket(run) === name);
    if (rows.length) sections.set(` ${name}`, rows); // a leading space keeps these apart from groups
  }
  const open = S.room.kind === "run" ? S.room.name : "";
  const out = [];
  for (const key of [...named, ...[...sections.keys()].filter((name) => name.startsWith(" "))]) {
    const rows = sections.get(key);
    const folded = S.hist.folded.has(key) && !query;
    out.push(`<button class="st-hsec${folded ? " is-folded" : ""}" data-do="hist-fold" data-key="${esc(key)}">${ICON.chevron}${esc(key.trim())}<em>${rows.length}</em></button>`);
    if (folded) continue;
    for (const run of rows) {
      const where = run.project ? `${projectName(projectOf(run.project.path), run.project.path)} · ` : "";
      out.push(`<button class="st-hrow${run.name === open ? " is-on" : ""}" data-do="open-run" data-name="${esc(run.name)}" title="${esc(titleOf(run))}"><span class="st-cluster">${faces(run, 2, 18)}</span><span><b>${esc(titleOf(run))}</b><small>${esc(where)}${esc(when(run.started))} · <i>${esc(stateLabel(run))}</i></small></span><span class="st-hact${run.pinned ? " is-pinned" : ""}"><span class="${run.pinned ? "is-on" : ""}" data-do="pin" data-name="${esc(run.name)}" title="${run.pinned ? "Unpin" : "Pin to the sidebar"}">${run.pinned ? ICON.pinned : ICON.pin}</span><span data-do="session-menu" data-name="${esc(run.name)}" title="More">${ICON.more}</span></span></button>`);
    }
  }
  if (!found.length) out.push(`<div class="st-empty">${query ? "Nothing matches." : S.hist.archived ? "Nothing is archived." : "Nothing has run yet."}</div>`);
  const list = $("hlist");
  const html = out.join("");
  if (list.dataset.html !== html) {
    list.innerHTML = html;
    list.dataset.html = html;
  }
  $("hfoot").innerHTML = S.hist.archived
    ? `<button data-do="hist-archived">Back to history</button><span>${plural(away, "run")} archived</span>`
    : `<span>${plural(pool.length, "run")}</span><span class="st-gap"></span>${away ? `<button data-do="hist-archived">Archived (${away})</button>` : ""}`;
}

async function mark(name, changes) {
  try {
    const data = await api("/api/session", { run: name, ...changes });
    const run = S.runs.find((one) => one.name === name);
    if (run) Object.assign(run, data.session);
    draw();
  } catch (error) {
    hint(error.message, true);
  }
}

function renamePopover(anchor, name) {
  const run = summaryOf(name);
  if (!run) return;
  const el = popover(anchor, `<b>Name</b><input type="text" value="${esc(titleOf(run))}" style="margin-top:6px"><div class="st-prow"><button class="st-btn is-main" data-do="save">Save</button>${run.label ? '<button class="st-btn" data-do="clear">Use what was asked</button>' : ""}</div>`, {
    save: () => mark(name, { label: el.querySelector("input").value }),
    clear: () => mark(name, { label: "" }),
  }, true);
  const input = el.querySelector("input");
  input.focus();
  input.select();
  input.addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    mark(name, { label: input.value });
    closePop();
  });
}

function groupPopover(anchor, name) {
  const run = summaryOf(name);
  if (!run) return;
  const groups = [...new Set(S.runs.map((one) => one.group).filter(Boolean))].sort((a, b) => a.localeCompare(b));
  const rows = groups.map((group) => `<button class="st-opt${group === run.group ? " is-on" : ""}" data-do="choose" data-group="${esc(group)}"><span><b>${esc(group)}</b></span>${group === run.group ? ICON.check : ""}</button>`).join("");
  const none = run.group ? '<button class="st-opt" data-do="choose" data-group=""><span><b>No group</b></span></button>' : "";
  const el = popover(anchor, `<h4>Group</h4>${rows}${none}<h4>A new group</h4><input type="text" placeholder="For example: Uploads"><div class="st-prow"><button class="st-btn" data-do="add">Put it there</button></div>`, {
    choose: (data) => mark(name, { group: data.group }),
    add: () => {
      const value = el.querySelector("input").value.trim();
      if (!value) return "stay";
      mark(name, { group: value });
      return null;
    },
  }, true);
}

function sessionMenu(anchor, name) {
  const run = summaryOf(name);
  if (!run) return;
  popover(anchor, `<div class="st-menu"><button data-do="pin">${run.pinned ? "Unpin from the sidebar" : "Pin to the sidebar"}</button><button data-do="rename">Rename…</button><button data-do="group">${run.group ? "Move to another group…" : "Put in a group…"}</button><button data-do="archive">${run.archived ? "Unarchive" : "Archive"}</button></div>`, {
    pin: () => mark(name, { pinned: !run.pinned }),
    rename: () => {
      setTimeout(() => renamePopover(anchor, name), 0);
    },
    group: () => {
      setTimeout(() => groupPopover(anchor, name), 0);
    },
    archive: () => {
      mark(name, { archived: !run.archived });
      if (!run.archived) hint("Archived. It is under History, in Archived. Nothing was deleted.");
    },
  });
}

const SLASH = [
  ["/solo", "one agent does it", "draft"],
  ["/pair", "one builds, another reviews; or two answer side by side", "draft"],
  ["/team", "one plans, several try it, each is reviewed", "draft"],
  ["/rounds 4", "how many times work may go back", "draft"],
  ["/effort deep", "light, balanced, deep or default", "draft"],
  ["/start", "start what is on the stage", "draft"],
  ["/stop", "stop this run", "live"],
  ["/keep", "keep the chosen result", "done"],
  ["/new", "a new room", "any"],
];

function sayMode() {
  if (S.room.kind === "draft") return "draft";
  return isLive() ? "live" : "done";
}

function paintDock(graph) {
  const bench = $("bench");
  const mode = sayMode();
  const observing = Boolean(S.room.kind === "run" && S.run.meta?.spec?.research);
  $("say").hidden = observing;
  if (observing) {
    bench.hidden = $("sug").hidden = $("slash").hidden = $("icard").hidden = true;
    $("latest").hidden = S.follow;
    $("help").textContent = "Observation only · Notes and group messages are saved in this conversation.";
    return;
  }
  const cardParent = S.advanced ? $("saywrap") : $("log");
  if ($("icard").parentElement !== cardParent) {
    if (S.advanced) cardParent.prepend($("icard"));
    else cardParent.appendChild($("icard"));
  }
  $("latest").hidden = S.advanced || S.follow;
  if (!S.advanced) {
    bench.hidden = true;
    paintPrompt(graph, mode);
    paintIntentCard();
    return;
  }
  const ready = new Set(readyModels());
  const shown = [...S.models.filter((model) => model.startsWith("claude:")).slice(0, 4), ...S.models.filter((model) => model.startsWith("codex:")).slice(0, 3)];
  const faces = shown
    .map((model) => `<span class="st-bav${ready.has(model) ? "" : " is-off"}" data-model="${esc(model)}" title="${esc(person(model).name)}${ready.has(model) ? "" : " · unavailable"}">${avatar(person(model), 32)}</span>`)
    .join("");
  const draft = S.draft;
  const coding = Boolean(draft && draft.repo);
  const current = draft?.flow?.mode || "direct";
  const arrangements = MODES.map((label) => {
    const id = label.toLowerCase();
    const title = id === "direct" && coding ? "One builder in the selected project" : id === "custom" ? "Begin an empty workflow" : label;
    return `<button class="st-barr${current === id ? " is-on" : ""}" data-do="mode" data-mode="${id}" title="${title}"${S.busy ? " disabled" : ""}>${label}</button>`;
  }).join("");
  const benchHTML = mode === "draft" ? `${draft.flow ? "" : `<div class="st-brow">${faces}</div>`}<div class="st-barrs">${arrangements}</div>` : "";
  bench.hidden = mode !== "draft";
  if (bench.dataset.html !== benchHTML) {
    bench.innerHTML = benchHTML;
    bench.dataset.html = benchHTML;
  }
  const input = $("input");
  const sug = $("sug");
  rendered.delete($("to"));
  $("to").innerHTML = ICON.everyone;
  let line = "";
  let warm = false;
  if (mode === "draft") {
    input.disabled = false;
    const seats = graph.seats || [];
    const one = seats.length === 1 ? seats[0].who : null;
    const project = projectOf(draft.repo);
    const where = project ? ` in ${project.name}` : "";
    if (one) $("to").innerHTML = avatar(one, 24);
    if (draft.text) input.placeholder = "Refine the request or workflow…";
    else if (coding) input.placeholder = one ? `Tell ${one.short} what you want done${where}` : `Tell the team what you want done${where}`;
    else input.placeholder = one ? `Ask ${one.short} anything` : "Ask them anything";
    if (draft.pendingLimits?.dirty) [line, warm] = ["Unapplied changes in Limits. Press Apply in Limits or Validate before starting.", true];
    else if (draft.flow && !draft.flow.spec.nodes.length) line = "";
    else if (draft.checking) line = "Checking…";
    else if (draft.error) [line, warm] = [draft.error, true];
    else if (draft.proposal && draft.proposal.problems.length && (draft.text || draft.flow)) [line, warm] = [draft.proposal.problems[0], true];
    else if (draft.flow && draft.proposal) {
      const gates = draft.proposal.shape.gates;
      line = gates.length ? `Must pass · ${gates.join(", ")}` : "No gates. This workflow can only finish unverified.";
      warm = !gates.length;
    }
    else if (draft.proposal && draft.text) line = "Proposal ready. Press Start at top right, or type / for commands.";
  } else if (mode === "live") {
    const target = sayTarget(graph);
    input.disabled = !target;
    if (!target) input.placeholder = "An answer is one call, so there is no next round to read a note in. Stop is at the top right.";
    else if (target.to === "all") input.placeholder = "Tell everyone something: each reads it before its next round";
    else input.placeholder = `Tell ${target.who.short} something: it reads it before its next round`;
    if (target && target.who) $("to").innerHTML = avatar(target.who, 24);
  } else {
    input.disabled = false;
    const talking = S.run && S.run.mode === "ask" && graph.seats.length;
    input.placeholder = talking ? "Ask a follow-up…" : "Ask about this result…";
    if (talking && graph.seats.length === 1) $("to").innerHTML = avatar(graph.seats[0].who, 24);
  }
  paintIntentCard();
  sug.hidden = !line;
  sug.classList.toggle("is-warm", warm);
  sug.innerHTML = line ? `${warm ? ICON.warn : ""}<span>${esc(line)}</span>` : "";
  paintInput();
}

let inputFrame;
function paintInput() {
  const input = $("input");
  const send = $("send");
  const expanded = S.expanded;
  $("say").classList.toggle("is-expanded", expanded);
  $("expand").setAttribute("aria-expanded", String(expanded));
  $("expand").title = expanded ? "Collapse prompt" : "Expand prompt";
  $("expand").setAttribute("aria-label", $("expand").title);
  updateHTML($("expand"), expanded ? ICON.shrink : ICON.expand);
  input.readOnly = S.resolving || Boolean(S.busy);
  const frame = [input.clientWidth, expanded, S.advanced, input.value, input.placeholder, window.innerHeight];
  if (!inputFrame || frame.some((value, i) => value !== inputFrame[i])) {
    const scroll = input.scrollTop;
    input.style.height = "0px";
    input.style.height = `${input.scrollHeight}px`;
    input.scrollTop = scroll;
    inputFrame = frame;
  }
  send.disabled = !input.value.trim() || input.disabled || input.readOnly;
  send.classList.toggle("is-ready", !send.disabled);
  updateHTML(send, ICON.up);
}

function paintPrompt(graph, mode) {
  const input = $("input");
  const draft = S.draft;
  const repo = mode === "draft" ? draft.repo : summaryOf(S.room.name)?.project?.path || "";
  const name = projectName(projectOf(repo), repo);
  $("sug").hidden = true;
  input.disabled = false;
  let target = "";
  let caption = "";
  let help = "Enter to send · Shift + Enter for a new line";
  if (mode === "draft") {
    input.placeholder = draft.text ? "Refine the request or adjust the plan…" :
      projectOf(repo)?.git === false ? "Ask about this folder…" : "Ask a question or describe a code change…";
    target = `<button type="button" class="chat-repo" data-do="project" title="${esc(repo || "Select a local folder")}">${ICON.folder}<span>${esc(repo ? name : "No project")}</span>${ICON.chevron}</button>`;
    if (draft.editing) {
      target += '<button type="button" class="chat-link" data-do="cancel-edit">Cancel edit</button>';
      input.placeholder = "Replace your request…";
      help = "Enter to replace the request · Esc to cancel";
    } else caption = draft.answer ? "Read only" : draft.flow ? draft.flow.spec.name || "Workflow" : "";
  } else if (mode === "live") {
    const canSteer = sayTarget(graph) && !S.stopAsked;
    input.disabled = !canSteer;
    input.placeholder = canSteer ? "Send guidance to the next agent…" :
      S.stopAsked ? "Stopping…" : "This run can’t receive messages while working.";
    target = ICON.everyone;
    caption = canSteer ? "Steer this run" : "Working";
    help = canSteer ? "Notes are read before the next agent step. A call in progress won’t see them." : "You can stop this run above.";
    if (canSteer && canAdjustTeam(S.run.meta?.spec)) help = "Notes reach the next agent step. Model and team changes need a new approval.";
  } else {
    const linked = canContinue(S.run);
    const team = canAdjustTeam(S.run.meta?.spec);
    input.placeholder = linked ? "Ask a follow-up…" : team ? "Ask about this run or adjust the team…" :
      "Ask what changed or why a check failed…";
    caption = linked ? "Continue conversation" : team ? "Engineering team" : "From the run log";
    target = `<button type="button" class="chat-repo" data-do="new-here" title="Start a new task${repo ? " in " + esc(name) : ""}">${ICON.plus}<span>New task${repo ? " in " + esc(name) : ""}</span></button>`;
    if (!linked) help = team ? "Questions use recorded evidence. Changes need a new approval." :
      "Questions use recorded evidence. Choose New task for more work.";
  }
  updateHTML($("to"), target);
  $("caption").textContent = caption;
  $("help").textContent = help;
  paintInput();
}

function paintIntentCard() {
  const box = $("icard");
  if (!box) return;
  const card = !S.advanced && S.intentCard?.kind === "engineering" && !S.draft?.repo ? null : S.intentCard;
  const draft = S.room.kind === "draft" ? S.draft : null;
  const conflicts = draft?.proposal?.conflicts || [];
  const ambiguous = draft?.proposal?.ambiguous_roles || [];

  if (!card && !conflicts.length && !ambiguous.length) {
    box.hidden = true;
    box.innerHTML = "";
    delete box.dataset.html;
    return;
  }

  let tone = "";
  let html = "";
  const dismiss = `<button class="st-x" type="button" data-do="dismiss-icard" aria-label="Dismiss">${ICON.x}</button>`;

  if (card?.kind === "conversation") {
    const labels = { run: "Open run", tests: "See failing check", "step-evidence": "See step",
      change: "View changes", answer: "View answer", summary: "Summary" };
    const links = (card.links || []).map((link, idx) => {
      if (link.open === "run" && link.run === S.room.name) return "";
      const action = link.open === "step-evidence" && link.type === "review" ? "See review" : labels[link.open];
      const label = S.advanced ? link.label : action || link.label;
      return `<button class="st-btn${idx === 0 ? " is-main" : ""}" type="button" data-do="evidence-link"
        data-open="${esc(link.open)}" data-index="${idx}">${esc(label)}</button>`;
    }).join("");
    const askModel = S.room.kind === "run" && canContinue(S.run) && !isLive()
      ? `<button class="st-btn" type="button" data-do="continue-ask" data-text="${esc(card.question)}">Preview model follow-up</button>` : "";
    const heading = card.source === "proposal" ? "Current proposal" : "Evidence from the run log";
    html = `<div class="st-icard-h">${ICON.doc}<span>${S.advanced ? esc(card.question) : heading}</span>${dismiss}</div>
      <div class="st-icard-b">${esc(card.display || card.answer)}</div>
      ${card.display ? `<details><summary>Full evidence</summary><pre class="chat-evidence-detail">${esc(card.answer)}</pre></details>` : ""}
      ${links || askModel ? `<div class="st-prow">${links}${askModel}</div>` : ""}`;
  } else if (card?.kind === "diagnostics") {
    tone = card.conflicts?.length ? "is-bad" : "is-warm";
    const items = (card.findings || []).map((f) => `<li>${esc(f)}</li>`).join("");
    const fixBtns = (card.conflicts || []).filter((c) => draft?.flow?.spec?.nodes?.some((n) => n.id === c.step)).map((c) =>
      `<button class="st-btn is-stop" type="button" data-do="role-clear" data-step="${esc(c.step)}">Remove "${esc(c.text)}" from ${esc(c.step)}</button>`
    ).join("");
    const smokeBtn = card.smoke_test ? `<button class="st-btn is-main" type="button" data-do="approve-smoke">${esc(card.smoke_test.label)}</button>` : "";
    html = `<div class="st-icard-h">${ICON.warn}<span>Diagnostics · zero provider calls made</span>${dismiss}</div>
      <ul class="st-icard-list">${items}</ul>
      <div class="st-prow">${smokeBtn}${fixBtns}</div>`;
  } else if (card?.kind === "modify") {
    const d = card.diff;
    const changes = [...d.added_steps, ...d.removed_steps, ...d.changed_steps, ...d.added_edges, ...d.removed_edges, ...d.changed_limits];
    const checks = (d.affected_checks || []).map((c) => `<li>${esc(c)}</li>`).join("");
    html = `<div class="st-icard-h">${ICON.branch}<span>${S.advanced ? "Graph modified" : "Plan updated"} · request ${d.objective_preserved ? "preserved" : "updated"}</span>${dismiss}</div>
      ${changes.length ? `<div class="st-icard-b">${esc(changes.join("  ·  "))}</div>` : ""}
      ${checks ? `<ul class="st-icard-list">${checks}</ul>` : ""}
      <div class="st-prow"><button class="st-btn" type="button" data-do="undo-flow">${S.advanced ? "Undo graph change" : "Undo change"}</button></div>`;
  } else if (card?.kind === "clarify" || card?.kind === "engineering") {
    tone = "is-warm";
    const prereqs = (card.prerequisites || []).map((p) => `<li>${esc(p)}</li>`).join("");
    const projBtns = (card.projects || []).map((p) => `<button class="st-btn" type="button" data-do="pick-intent-repo" data-path="${esc(p.path)}">${ICON.folder}${esc(p.name)}</button>`).join("");
    const browse = card.kind === "engineering" ? '<button class="st-btn" type="button" data-do="project">Choose folder…</button>' : "";
    const reading = (card.choices || []).some((c) => ["reading", "owner"].includes(c.act));
    const revise = card.kind === "clarify" && !reading && draft && !$("input").value && card.pendingText ?
      '<button class="st-btn" type="button" data-do="revise">Revise message</button>' : "";
    const choices = (card.choices || []).map((c, idx) => `<button class="st-btn${idx === 0 ? " is-main" : ""}" type="button" data-do="clarify-choice" data-index="${idx}">${esc(c.label)}</button>`).join("");
    html = `<div class="st-icard-h">${ICON.warn}<span>${esc(card.question || "Missing prerequisites")}</span>${dismiss}</div>
      ${prereqs ? `<ul class="st-icard-list">${prereqs}</ul>` : ""}
      ${projBtns || browse || choices || revise ? `<div class="st-prow">${projBtns}${browse}${choices}${revise}</div>` : ""}`;
  } else if (card?.kind === "create") {
    html = `<div class="st-icard-h">${ICON.branch}<span>${esc(card.summary)}</span>${dismiss}</div>
      ${card.needsTask ? '<div class="st-icard-b">Enter the question or objective below, then press Start.</div>' : ""}`;
  } else if (conflicts.length) {
    tone = "is-bad";
    const first = conflicts[0];
    html = `<div class="st-icard-h">${ICON.warn}<span>Launch blocked · conflicting instruction in ${esc(first.source)}</span></div>
      <div class="st-icard-b">Saved text "${esc(first.text)}" conflicts with your objective "${esc(draft.text)}".</div>
      <div class="st-prow">
        <button class="st-btn is-main" type="button" data-do="role-clear" data-step="${esc(first.step)}">Remove conflicting instruction</button>
        <button class="st-btn" type="button" data-do="role-edit" data-step="${esc(first.step)}">Edit step</button>
      </div>`;
  } else if (ambiguous.length) {
    tone = "is-warm";
    const first = ambiguous[0];
    html = `<div class="st-icard-h">${ICON.warn}<span>Saved instruction in ${esc(first.source)}</span></div>
      <div class="st-icard-b">"${esc(first.text)}" — choose whether to retain as reusable role guidance, edit, or remove:</div>
      <div class="st-prow">
        <button class="st-btn is-main" type="button" data-do="role-retain" data-step="${esc(first.step)}">Retain as role</button>
        <button class="st-btn" type="button" data-do="role-edit" data-step="${esc(first.step)}">Edit</button>
        <button class="st-btn is-stop" type="button" data-do="role-clear" data-step="${esc(first.step)}">Remove</button>
      </div>`;
  }

  box.hidden = false;
  box.className = `st-icard st-glass${tone ? " " + tone : ""}`;
  if (box.dataset.html !== html) {
    box.innerHTML = html;
    box.dataset.html = html;
  }
}

// Who a message would reach right now: the take that is selected, or everyone building.
// Null when nothing said could be acted on (an answer is a single call).
function sayTarget(graph) {
  if (S.run?.meta?.spec?.research) return null;
  if (S.room.kind !== "run" || !S.run || !hears(S.run.mode) || !isLive()) return null;
  const node = findNode(graph, S.selected);
  let take = null;
  if (node && node.kind === "group" && node.type === "take") take = node;
  else if (node) take = takeOf(graph, node.id);
  // A workflow's first stretch is everyone, and so is a single take.
  if (take && S.run.mode === "flow" && !/^b\d+$/.test(take.id)) return { to: "all", who: take.members[0] ? take.members[0].who : null };
  if (take) return { to: take.id, who: take.members[0].who };
  return { to: "all", who: null };
}

function paintSlash() {
  const input = $("input");
  const el = $("slash");
  const typed = input.value.trim();
  const mode = sayMode();
  if (!typed.startsWith("/")) {
    el.hidden = true;
    return;
  }
  const word = typed.split(/\s+/)[0];
  const rows = SLASH.filter(([command, , where]) => (where === "any" || where === mode) && command.split(" ")[0].startsWith(word) && (mode !== "draft" || !S.draft.flow || ["/new", "/start"].includes(command)));
  el.hidden = !rows.length;
  el.innerHTML = rows.map(([command, what], index) => `<button type="button" data-do="slash" data-command="${esc(command)}" class="${index === 0 ? "is-on" : ""}"><b>${esc(command)}</b><span>${esc(what)}</span></button>`).join("");
}

// ---------------------------------------------------------------- the inspector

function findNode(graph, id) {
  if (!graph || !id) return null;
  return flatNodes(graph.columns.flat()).find((node) => node.id === id) || null;
}

function effortSeg(current, action, seat, unset, model = "") {
  const options = [["", unset], ...effortsOf(model).map((effort) => [effort.id, effort.name])];
  return `<div class="st-seg">${options.map(([id, name]) => `<button class="${(current || "") === id ? "is-on" : ""}" data-do="${action}" data-seat="${esc(seat)}" data-id="${id}">${esc(name)}</button>`).join("")}</div>`;
}

// `writers` keeps to the models that can change files: only those can build.
function modelOptions(current, slot, removable, writers = false) {
  const ready = readyModels().filter((model) => !writers || ["claude", "codex"].includes(model.split(":")[0]));
  const rows = ready
    .map((model) => {
      const who = person(model);
      const known = listed(model);
      const proof = known?.check ? (known.check.effective ? `last reported ${known.check.effective}` : "answered when last checked") : known?.default ? "default · not checked yet" : model;
      return `<button class="st-opt${model === current ? " is-on" : ""}" data-do="assign" data-slot="${esc(slot)}" data-model="${esc(model)}">${avatar(who, 24)}<span><b>${esc(who.name)}</b><small>${esc(proof)}</small></span>${model === current ? ICON.check : ""}</button>`;
    })
    .join("");
  const remove = removable ? `<button class="st-opt" data-do="assign" data-slot="${esc(slot)}" data-model="">${ICON.minus}<span><b>Nobody</b><small>take this seat away</small></span></button>` : "";
  return rows + remove;
}

function transcriptHTML(node) {
  const parts = transcript(S.run, node);
  if (!parts.length) return '<p class="st-icap">Nothing yet.</p>';
  const out = [];
  for (const part of parts) {
    if (part.kind === "start") {
      if (part.label) out.push(`<div class="st-tr-h">${esc(part.label)}</div>`);
    } else if (part.kind === "text") {
      out.push(`<div class="st-tr-t">${esc(part.text.trim())}</div>`);
    } else if (part.kind === "tool") {
      const detail = String(part.detail || "").replace(/^.*\/work\//, "");
      out.push(`<div class="st-tr-a"><span>${esc(part.name === "thinking" ? "Thinking" : `${part.name} ${detail}`)}</span></div>`);
    } else if (part.kind === "code") {
      out.push(`<div class="st-tr-c">${esc(part.code.trim())}${part.output ? `\n\n→ ${esc(part.output.trim())}` : ""}</div>`);
    } else if (part.kind === "error") {
      out.push(`<div class="st-tr-e">${esc(part.text)}</div>`);
    } else if (part.kind === "end") {
      const bits = [part.ok ? "Finished" : part.error === "stopped" ? "Stopped" : "Failed", seconds(part.seconds)];
      if (part.calls) bits.push(plural(part.calls, "call"));
      if (part.cost !== null && part.calls) bits.push(money(part.cost));
      out.push(`<div class="st-tr-a"><span>${esc(bits.filter(Boolean).join(" · "))}</span></div>`);
    }
  }
  return `<div class="st-tr">${out.join("")}</div>`;
}

function paintInspector(graph, node) {
  const draft = S.room.kind === "draft";
  const close = `<button class="st-x" data-do="deselect" aria-label="Close">${ICON.x}</button>`;
  let body = "";
  let foot = "";
  if (node.kind === "step") {
    body = inspector(S.draft.flow.spec, node.step, readyModels(), effortsOf);
    foot = '<button class="st-btn" data-do="add-step">Insert after</button><button class="st-btn is-stop" data-do="remove-step">Remove step</button>';
  } else if (node.kind === "seat") {
    const who = node.who;
    body += `<div class="st-ih">${avatar(who, 40)}<div><b>${esc(who.name)}</b><span>${esc(node.part)}${node.round ? ` · round ${node.round} of ${node.rounds}` : ""}</span></div>${close}</div>`;
    if (draft) {
      const request = S.draft.proposal.request;
      const removable = node.slot === "plan" || node.slot === "review" || (node.slot.startsWith("agent:") && String(request.agent).split(",").length > 1) || (node.slot.startsWith("ask:") && String(request.agents).split(/\s+/).length > 1);
      const fixed = node.slot.startsWith("layer:") && node.slot !== "layer:0";
      body += '<div class="st-il">Who sits here</div>';
      body += modelOptions(node.model, node.slot, removable);
      if (node.slot === "review") body += '<p class="st-icap">With several reviewers named, each take is reviewed by one from the other family when there is one.</p>';
      if (fixed) body += '<p class="st-icap">The team takes the chosen models in turn. Choosing one here adds it to that turn.</p>';
      if (node.seat) {
        const own = (S.draft.efforts || {})[node.seat] || "";
        body += `<div class="st-il">Effort</div>${effortSeg(own, "seat-effort", node.seat, "As the rest", node.model)}`;
        body += `<p class="st-icap">${own ? "Set for this seat alone." : `The run's setting: ${esc(effortName(S.draft.effort) || "each model's own")}.`}</p>`;
      }
      // What could join: a second pair of eyes, a plan first, or another attempt beside this one.
      if (request.mode === "build") {
        if (!request.review) foot += '<button class="st-btn" data-do="add-seat" data-slot="review">Add a reviewer</button>';
        if (!request.plan) foot += '<button class="st-btn" data-do="add-seat" data-slot="plan">Add a plan first</button>';
        foot += '<button class="st-btn" data-do="add-seat" data-slot="agent:new">Add another take</button>';
      } else if (request.mode === "ask") {
        foot += '<button class="st-btn" data-do="add-seat" data-slot="ask:new">Ask another too</button>';
      }
    } else {
      if (node.error) body += `<p class="st-ip st-bad">${esc(node.error)}</p>`;
      // Effort and model for a seat are a build's to change as it works; a workflow's
      // steps are changed in the workflow.
      const busy = isLive() && node.role === "builds" && ["working", "waiting"].includes(node.state);
      const working = busy && S.run.mode === "build";
      if (node.notes && node.notes.length) {
        body += '<div class="st-il">What you told it</div>';
        const words = {
          sent: "Sent · waiting for next agent step",
          delivered: "Delivered · read before its next round",
          received: "Received",
          answered: "Answered",
          read: "Read",
          missed: "Not read: it had finished",
          refused: "Could not be done",
        };
        body += node.notes
          .map((note) => {
            let status = "";
            if (note.state === "read") status = `Read in round ${note.round}`;
            else if (note.state === "received") {
              status = `Received by ${note.responder || node.who.name}${note.step ? ` · ${note.step} visit ${note.visit || 1}` : ""}`;
            } else if (note.state === "answered") {
              status = `Answered by ${note.responder || node.who.name}${note.step ? ` · ${note.step} visit ${note.visit || 1}` : ""}`;
            } else if (note.setting) {
              status = "Not used: it had finished before its next round";
            } else {
              status = words[note.state] || note.state;
            }
            const ev = note.evidence;
            const evBits = ev ? [ev.step && `step ${ev.step}`, ev.visit && `visit ${ev.visit}`, ev.outcome, ev.revision && `rev ${ev.revision}`].filter(Boolean) : [];
            const replyBlock = note.reply
              ? `<div class="st-msg-reply"><div>${esc(note.reply)}</div>${evBits.length ? `<small class="st-msg-ev">Evidence · ${esc(evBits.join(" · "))}</small>` : ""}${note.raw ? `<details class="st-raw"><summary>Raw JSON</summary><pre>${esc(note.raw)}</pre></details>` : ""}</div>`
              : "";
            return `<div class="st-msg is-you"><div>${esc(note.text)}</div><small>${esc(status)}${note.to === "all" ? " · sent to everyone" : ""}</small>${replyBlock}</div>`;
          })
          .join("");
      }
      if (working) {
        const waiting = (node.waiting || []).find((item) => item.kind === "effort");
        body += `<div class="st-il">Effort</div>${effortSeg(waiting ? waiting.value : node.effort, "live-effort", node.seat, "Default", node.model)}`;
        body += `<p class="st-icap">${waiting ? "Applies from its next round." : "A change applies from its next round."}</p>`;
        body += '<div class="st-il">Who builds this take</div>';
        body += modelOptions(node.model, `live:${node.seat}`, false, true);
        body += '<p class="st-icap">A change takes over from the next round, in the same checkout.</p>';
      }
      body += '<div class="st-il">What it did</div>';
      body += transcriptHTML(node);
      const rows = [[node.model.startsWith("codex:") ? "Model requested" : "Model", node.model]];
      if (node.calls) rows.push(["Model calls", String(node.calls)]);
      if (node.seconds) rows.push(["Time working", seconds(node.seconds)]);
      if (node.calls && node.priced) rows.push(["Cost", money(node.cost, node.estimated)]);
      if (node.read || node.wrote) rows.push(["Tokens", `${node.read.toLocaleString()} read · ${node.wrote.toLocaleString()} written`]);
      body += `<div class="st-il">In numbers</div>${rows.map(([key, value]) => `<div class="st-kv"><span>${esc(key)}</span><b>${esc(value)}</b></div>`).join("")}`;
      const task = S.run.agents.get(node.runs[node.runs.length - 1])?.task;
      if (task) foot += '<button class="st-btn" data-do="asked">What it was asked</button>';
      const group = takeOf(graph, node.id);
      if (group && node.role === "builds" && group.round) foot += `<button class="st-btn" data-do="change" data-take="${esc(group.id)}">See its change</button>`;
      if (group && busy && /^b\d+$/.test(group.id) && !group.stopping && graph.columns.flat().filter((one) => one.kind === "group" && one.type === "take" && /^b\d+$/.test(one.id)).length > 1) foot += `<button class="st-btn is-stop" data-do="stop-take" data-take="${esc(group.id)}">Stop this take</button>`;
    }
  } else if (node.kind === "tests") {
    body += `<div class="st-ih"><div><b>Tests</b><span>${node.round ? `round ${node.round}` : "not run yet"}</span></div>${close}</div>`;
    if (draft) {
      const checks = (S.draft.proposal.checks && S.draft.proposal.checks.lines) || [];
      body += '<div class="st-il">What must pass</div>';
      body += checks.length ? `<div class="st-tr-c">${esc(checks.map((line) => line.slice(line.indexOf("=") + 1)).join("\n"))}</div><p class="st-icap">${esc(S.draft.proposal.checks.source)}. Run for the agents after every round: they cannot mark their own work as done.</p>` : '<p class="st-ip st-dim">Nothing is tested. The review decides.</p>';
      foot += '<button class="st-btn" data-do="checks">Change what must pass</button>';
    } else if (!node.history.length) body += `<p class="st-ip st-dim">${esc(node.names.join(", ") || "No checks")} will run after each round. Passing them is what counts as done.</p>`;
    for (const check of node.history.slice().reverse()) {
      body += `<div class="st-kv"><span>${check.round ? `Round ${check.round} · ` : ""}${esc(check.name)}</span><b class="${check.status === "PASS" ? "st-good" : "st-bad"}">${check.status === "PASS" ? "pass" : "fail"}</b></div>`;
      if (check.detail && check.status !== "PASS") body += `<div class="st-tr-c">${esc(check.detail)}</div>`;
    }
  } else {
    const seats = flatNodes(node.members).filter((one) => one.kind === "seat");
    if (node.lead) seats.unshift(node.lead);
    body += `<div class="st-ih"><div><b>${esc(node.title)}</b><span>${esc(plural(seats.length, "agent"))}${node.why ? ` · ${esc(node.why)}` : ""}</span></div>${close}</div>`;
    if (node.type === "team" && seats.length > 3) {
      const current = S.density.get(node.id) || "";
      body += `<div class="st-il">How much to show</div><div class="st-seg">${[["", "Auto"], ["tile", "Tiles"], ["line", "Lines"], ["dot", "Dots"]].map(([id, label]) => `<button class="${current === id ? "is-on" : ""}" data-do="density" data-id="${esc(node.id)}" data-mode="${id}">${label}</button>`).join("")}</div>`;
    }
    body += '<div class="st-il">Who is in it</div>';
    body += seats.slice(0, 200).map((one) => `<button class="st-rowb" data-do="select" data-id="${esc(one.id)}">${avatar(one.who, 20)}<span>${esc(one.who.short)} · ${esc(one.part)}</span><em>${esc(one.state === "planned" ? "" : one.state)}</em></button>`).join("");
    if (!draft && node.type === "take" && node.round) foot += `<button class="st-btn" data-do="change" data-take="${esc(node.id)}">See its change</button>`;
  }
  const insb = $("insb");
  const key = `${S.selected}|${body.length}|${foot.length}`;
  if (insb.dataset.html !== body) {
    const stick = insb.dataset.key && insb.dataset.key.split("|")[0] === S.selected && insb.scrollHeight - insb.scrollTop - insb.clientHeight < 40;
    insb.innerHTML = body;
    insb.dataset.html = body;
    if (stick && S.room.kind === "run" && isLive()) insb.scrollTop = insb.scrollHeight;
    if (node.kind === "step" && insb.dataset.key?.split("|")[0] !== S.selected) insb.scrollTop = 0;
  }
  insb.dataset.key = key;
  if ($("insf").dataset.html !== foot) {
    $("insf").innerHTML = foot;
    $("insf").dataset.html = foot;
  }
}

function takeOf(graph, seatId) {
  for (const node of graph.columns.flat()) {
    if (node.kind === "group" && node.type === "take" && node.members.some((member) => member.id === seatId)) return node;
  }
  return null;
}

// ---------------------------------------------------------------- sheets

async function showChange(takeId) {
  const name = S.room.name;
  const group = findNode(S.graph, takeId);
  const flow = S.run.mode === "flow";
  const single = !group || !S.run.meta || (flow ? !group.branch || group.alone : (S.run.meta.builders || 1) === 1);
  const branch = single ? "" : flow ? group.branch : `team/${name}-${takeId}`;
  const title = group ? (single ? "The change" : `${group.title}: the change`) : "The change";
  sheet(title, "Loading…", '<div class="st-empty">Reading the change…</div>');
  const loading = $("sheet").firstChild;
  const data = await loadChange(name, branch);
  if (!data || !loading || $("sheet").firstChild !== loading || S.room.kind !== "run" || S.room.name !== name) return;
  if (data.error) {
    sheet(title, "", `<div class="st-empty">${esc(data.error)}</div>`, { narrow: true });
    return;
  }
  const chosen = group ? group.chosen : true;
  const current = chosen && currentChange(S.run, data);
  const keepButton = current && (data.kept || data.accept) ? (data.kept ? `<span class="st-btn is-done">${ICON.check} Accepted</span>` : `<button class="st-btn is-main" data-do="keep" data-run="${esc(name)}" data-revision="${esc(data.revision)}">Accept changes</button>`) : "";
  sheet(title, `${statLine(data.stat) || "no changes"}${data.truncated ? " · only the first part is shown" : ""}`, diffHTML(data.diff) + terminalDiffHTML(data), { actions: keepButton });
}

function showQueue(reset = true) {
  const info = summarizeQueue(S.queue);
  if (!reset && $("sheet").firstChild) {
    const bodyEl = $("sheet").querySelector(".st-sb");
    if (bodyEl) bodyEl.innerHTML = queueSheetHTML(S.queue);
    return;
  }
  sheet("Queue", info.status, queueSheetHTML(S.queue));
  S.activeSheet = "queue";
}

async function runQueueAction(body) {
  try {
    S.queue = await api("/api/queue", body);
    if (S.activeSheet === "queue") showQueue(false);
    draw();
  } catch (error) {
    hint(error.message, true);
  }
}

function refreshAgentLogs(run) {
  const host = $("sheet").querySelector("[data-agent-logs]");
  if (!host || run !== S.run || host.dataset.agentLogs !== run.name) return;
  const scroller = host.parentElement;
  const atEnd = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 24;
  const focused = host.contains(document.activeElement);
  updateHTML(host, renderAgentLogs(run.logs, run.logAgent));
  if (focused) host.querySelector('[aria-pressed=true]')?.focus({ preventScroll: true });
  if (atEnd && scroller.scrollTop) scroller.scrollTop = scroller.scrollHeight;
}

function showAgentLogs() {
  const run = S.run;
  if (!run?.logs.size) return;
  sheet("Agent logs", "Recorded activity · Times in UTC", `<div data-agent-logs="${esc(run.name)}"></div>`);
  S.activeSheet = "agent-logs";
  refreshAgentLogs(run);
  $("sheet").querySelector("[data-agent-logs]").addEventListener("click", (event) => {
    const id = event.target.closest("[data-log-agent]")?.dataset.logAgent;
    if (!id || !run.logs.has(id)) return;
    run.logAgent = id;
    refreshAgentLogs(run);
    $("sheet").querySelector(".st-sb").scrollTop = 0;
  });
}

function showResearch() {
  if (S.busy || S.resolving) return;
  S.drawer = S.hist.open = false;
  draw();
  sheet("Research mode", "Open session · No task", '<section data-research></section>', { narrow: true });
  S.activeSheet = "research";
  const host = $("sheet").querySelector("[data-research]");
  const models = readyModels().filter((id) => id.startsWith("claude:")).map(listed);
  mountResearch(host, models, api, async (body) => {
    if (S.busy || S.resolving) throw new Error("Another request is in progress.");
    S.busy = "research";
    try {
      const reply = await api("/api/start", body);
      const found = await findStartedRun(reply);
      if (host.isConnected) {
        closeSheet();
        if (found) {
          setView(false);
          openRun(found.name);
          return;
        }
      }
      hint("Research started. Open the session from history.");
    } finally {
      S.busy = "";
      draw();
    }
  });
}

function showEvals() {
  sheet("Evals", "Coding comparisons · stored locally", '<section class="ev"></section>');
  S.activeSheet = "evals";
  mountEvals($("sheet").querySelector(".ev"), api);
}

function showUsage(days = S.usageDays, reset = true) {
  S.usageDays = Number(days) || 0;
  keep("usageDays", String(S.usageDays));
  const bodyHTML = usageSheetHTML(S.runs, S.usageDays);
  if (!reset && $("sheet").firstChild) {
    const bodyEl = $("sheet").querySelector(".st-sb");
    if (bodyEl) bodyEl.innerHTML = bodyHTML;
    return;
  }
  sheet("Usage", "local runs and API list-price equivalents", bodyHTML);
  S.activeSheet = "usage";
}

async function showAnswer(node) {
  let text = "";
  if (node.seat) text = S.run.agents.get(node.seat)?.text || "";
  else {
    try {
      text = (await api(`/api/file?run=${encodeURIComponent(S.room.name)}&name=answer.md`)).text;
    } catch {
      text = S.graph.final || node.text;
    }
  }
  sheet("The answer", node.by ? `written by ${node.by}` : "", `<div class="st-prose">${esc(text.trim())}</div>`, { narrow: true });
}

// Said plainly in the app itself: what has been asked for and is not here yet.
const NOT_ON_STAGE = [
  ["Merging repository branches and pull requests", "Stage works in isolation on the selected commit. Acceptance applies a verified change locally. It does not publish changes or merge GitHub pull requests."],
  ["Starting live evaluations", "Evals runs offline comparisons. A live trial requires a separate, one-use approval from team eval. Gemini is a future adapter."],
  ["Saving unsent drafts across restarts", "Drafts stay in this window. Reloading or closing it clears unsent messages. Started runs remain in your history."],
  ["Unattended, unlimited Research", "Research uses tool-free Claude Code participants on a subscription. They take turns and can stay quiet. Only deliberately published entries appear. Stop ends that session. Pause keeps its remaining turns."],
  ["Freezing an active call", "Pause waits for active workflow steps, including their nested work, to finish. Stop cancels active work. Resuming a stopped step can repeat it. Direct runs and older workers have no checkpoint pause."],
  ["Interrupting an agent in the middle of a round", "What you tell a builder or workflow is received before the next agent step, not mid-call. Stopping a take or run is immediate."],
  ["Speaking to a standalone swarm or side-by-side answers", "Direct ask and standalone swarm calls have no multi-step inbox. Builds and workflows receive notes and show who answered."],
  ["Resuming a Direct run", "Only workflows keep checkpoints. Resume reuses completed calls and checks. An unfinished command may run again. Older checkpoints without integrity evidence cannot resume."],
  ["Changing the graph structure after Start", "During a run you can send notes, stop a take and adjust editable step settings. Add or connect steps before starting."],
  ["Working while the Mac is asleep or off", "Runs go on when the window closes and keep the Mac from idle sleep. A closed lid suspends them. An overnight run that a restart, crash or power cut interrupted goes on when this app starts, at most three times. Stage does not start the Mac, log in or open the app. Other runs need Resume."],
  ["Carrying a coding session directly into a new task", "A question with a saved session can continue after approval. Explanations use the run log. New coding work starts on a fresh isolated branch."],
  ["Live token-by-token context metering", "The workflow summary counts shared project records prepared per step after completion. In-call tool reads are separate."],
];

// The registry, as the tools report it: every model they list, and what a real call to it found.
async function showModels(only = []) {
  sheet("Models", only.length ? "calling each selected model once…" : "what your installed tools list", '<div class="st-empty">Reading…</div>', { narrow: true });
  const panel = $("sheet").firstChild;
  try {
    const data = only.length ? await api("/api/models/refresh", { only }) : await api("/api/models");
    S.registry = data.registry;
    if (data.providers) S.providers = data.providers;
    S.models = S.registry.models.map((model) => model.id);
    if (only.length && S.room.kind === "draft") propose();
  } catch (error) {
    if (!panel.isConnected) return;
    return sheet("Models", "", `<div class="st-empty">${esc(error.message)}</div>`, { narrow: true });
  }
  if (!panel.isConnected) return;
  const readiness = (S.providers || []).map((p) => `<div class="st-kv"><span>${esc(p.name)} (${esc(p.id)}:…)</span><b class="${p.ready ? "st-good" : "st-dim"}">${esc(p.ready ? "Ready" : `Unavailable · ${p.detail}`)}</b></div>`).join("");
  const tools = S.registry.providers.map((tool) => `<div class="st-kv"><span>${esc(tool.name)} catalogue</span><b>${tool.installed ? esc(tool.used ? "installed" : tool.note) : "not installed"}</b></div>`).join("");
  const rows = S.registry.models
    .map((model) => {
      const check = model.check;
      const proof = !check ? "not checked yet" : check.ok ? `answered${check.effective ? ` as ${check.effective}` : ""} · ${when(check.when)} ago` : `did not answer: ${check.error}`;
      return `<label class="st-opt"><input type="checkbox" name="probe" value="${esc(model.id)}">${avatar(person(model.id), 24)}<span><b>${esc(model.name)}${model.default ? " · default" : ""}</b><small>${esc(model.id)} · ${esc(proof)}</small><small>Effort · ${esc(model.efforts.join(", "))}</small></span></label>`;
    })
    .join("");
  sheet("Models", `${S.registry.models.length} listed by your tools`, `<div class="st-prose" style="white-space:normal">${readiness}${tools}<p class="st-icap">Select models to check. Each check makes a real call and can use your allowance.</p>${rows}</div>`, { narrow: true, actions: '<button class="st-btn" data-do="check-models" disabled>Check selected</button>' });
  $("sheet").firstChild.addEventListener("change", () => {
    $("sheet").querySelector("[data-do=check-models]").disabled = !$("sheet").querySelector("[name=probe]:checked");
  });
  draw();
  return null;
}

async function showNotYet() {
  let extra = [];
  try {
    extra = (await api("/api/models")).not_yet || [];
  } catch {
    extra = [];
  }
  const rows = [...NOT_ON_STAGE.map(([name, why]) => ({ name, why })), ...extra]
    .map((item) => `<p style="margin-bottom:10px"><b>${esc(item.name)}.</b> ${esc(item.why)}</p>`)
    .join("");
  sheet("What does not work yet", "Limits of the current interface", `<div class="st-prose" style="white-space:normal">${rows}</div>`, { narrow: true });
}

// ---------------------------------------------------------------- acting on the stage

function pickFor(anchor, slot, current, removable) {
  popover(anchor, `<h4>Who sits here</h4>${modelOptions(current, slot, removable)}`, { assign: (data) => assign(data.slot, data.model) }, true);
}

function roundsPopover(anchor) {
  const draft = S.draft;
  const request = draft.proposal.request;
  let rounds = Number(request.rounds) || 4;
  const el = popover(
    anchor,
    `<b>Going back</b><p>When a check fails or the reviewer says no, the work goes back to whoever built it, with the reason. After the last round it stops and tells you.</p><div class="st-prow"><span class="st-step"><button data-do="less">−</button><b>${rounds}</b><button data-do="more">+</button></span><span class="st-dim" style="align-self:center">rounds at most</span></div>`,
    {
      less: () => step(-1),
      more: () => step(1),
    },
    true,
  );
  function step(by) {
    rounds = Math.max(1, Math.min(20, rounds + by));
    el.querySelector(".st-step b").textContent = String(rounds);
    draft.rounds = rounds;
    propose();
    return "stay";
  }
}

// Keep the reviewed proposal unavailable until these commands are applied or discarded.
function watchCheckEdits(el) {
  const fields = [...el.querySelectorAll("input, textarea")];
  el.addEventListener("input", () => {
    const dirty = fields.some((field) => field.value !== field.defaultValue);
    if (editingChecks() === dirty) return;
    el.toggleAttribute("data-dirty-checks", dirty);
    updateApproval();
  });
  fields[0].focus();
}

function checksPopover(anchor) {
  const draft = S.draft;
  const lines = (draft.proposal.checks && draft.proposal.checks.lines) || [];
  const el = popover(
    anchor,
    `<b>What must pass</b><p>One command for each line, written as name=command. It is run for the agents after every round; they cannot mark their own work as done.</p><textarea class="st-field is-code" rows="3" spellcheck="false" style="margin-top:8px">${esc(lines.join("\n"))}</textarea><div class="st-prow"><button class="st-btn is-main" data-do="save">Use these</button><button class="st-btn" data-do="try">Try them now</button><button class="st-btn" data-do="discard">Discard</button></div><p class="st-icap" data-el="tried"></p>`,
    {
      discard: () => null,
      save: () => {
        draft.checks = el.querySelector("textarea").value;
        draft.untested = false;
        propose();
      },
      try: () => {
        const tried = el.querySelector("[data-el=tried]");
        tried.textContent = "Running them on the project as it is now…";
        api("/api/preflight", { repo: draft.repo, checks: el.querySelector("textarea").value.split("\n") })
          .then((data) => {
            tried.innerHTML = data.checks.map((check) => `<span class="${check.status === "PASS" ? "st-good" : "st-bad"}">${esc(check.name)}: ${check.status === "PASS" ? "passes" : "fails"} now</span> ${esc(check.detail)}`).join("<br>");
          })
          .catch((error) => {
            tried.textContent = error.message;
          });
        return "stay";
      },
    },
    true,
  );
  watchCheckEdits(el);
}

// The menu, a Finder drop and Projects + all reach the same project API.
// A delayed choice must never redirect a later conversation or change a plan under review.
let folderTicket = 0;
async function openNativeProject(path = "") {
  if (editingChecks()) return hint("Apply or discard your test commands before changing project.", true);
  const sheet = $("sheet").firstChild;
  const field = sheet?.querySelector("[name=repo]");
  if (sheet && !field || S.busy || S.resolving) return hint("Finish the current action before opening a folder.");
  const ticket = ++folderTicket;
  const room = S.room, draft = S.draft, intent = intentTicket, plan = proposing;
  const current = () => ticket === folderTicket && room === S.room && draft === S.draft &&
    intent === intentTicket && plan === proposing && !editingChecks() && !S.busy && !S.resolving && sheet === $("sheet").firstChild;
  try {
    const folder = path || await pickNativeFolder();
    if (!folder || !current()) return;
    if (field) {
      field.value = folder;
      field.dispatchEvent(new Event("change", { bubbles: true }));
      return;
    }
    const data = await api("/api/projects", { action: "add", path: folder });
    if (!current()) return;
    S.projects = data.projects;
    openAddedProject(data.path);
  } catch (error) {
    if (current()) hint(error.message, true);
  }
}

function openAddedProject(path) {
  const draft = S.draft;
  if (S.room.kind === "draft") {
    if (!settleLimits()) return;
    closePop();
    // Attach the first project to a waiting request. A different project
    // gets its own draft, with the original still available in the sidebar.
    if (draft.repo && draft.repo !== path &&
        (draft.flow || draft.text || draft.turns.length || $("input").value)) {
      keep("repo", path);
      return openDraft({ repo: path });
    }
  }
  setProject(path);
}

function projectPopover(anchor, addOnly = false) {
  const room = S.room;
  const repo = room.kind === "draft" ? S.draft.repo : "";
  const rows = addOnly ? "" : S.projects
    .filter((project) => project.exists !== false)
    .map((project) => {
      const rem = project.saved && project.path !== repo ? `<button class="st-x" data-do="remove-proj" data-path="${esc(project.path)}" title="Forget saved project settings" aria-label="Forget ${esc(project.name)}">${ICON.x}</button>` : "";
      return `<div class="st-wrow"><button class="st-opt${project.path === repo ? " is-on" : ""}" style="flex:1" data-do="choose" data-path="${esc(project.path)}">${ICON.folder}<span><b>${esc(project.name)}</b><small>${project.git === false ? "Read-only · " : ""}${esc(project.path.replace(/^\/Users\/[^/]+/, "~"))}</small></span></button>${rem}</div>`;
    }).join("");
  const browse = hasNativePicker() ? '<button class="st-btn" type="button" data-do="browse">Browse…</button>' : "";
  const options = addOnly ? "" : `<h4>Work in</h4>${rows}<button class="st-opt${repo ? "" : " is-on"}" data-do="choose" data-path="">${ICON.everyone}<span><b>No project</b><small>Ask without a project</small></span></button>`;
  const el = popover(anchor, `${options}<h4>Local folder</h4>
    <input type="text" aria-label="Project folder" placeholder="~/Projects/name" spellcheck="false">
    <p class="st-bad" role="alert"></p><div class="st-prow"><button class="st-btn is-main" data-do="add">Use this folder</button>${browse}</div>`, {
    choose: (data) => setProject(data.path),
    "remove-proj": ({path}) => {
      api("/api/projects", { action: "remove", path }).then((res) => {
        S.projects = res.projects;
        if (openPop === el) projectPopover(anchor);
        draw();
      }).catch((err) => hint(err.message, true));
      return "stay";
    },
    browse: () => {
      pickNativeFolder().then((folder) => {
        if (!folder || openPop !== el) return;
        el.querySelector("input").value = folder;
        el.querySelector("[data-do=add]").click();
      });
      return "stay";
    },
    add: (_, button) => {
      const path = el.querySelector("input").value.trim();
      if (!path || button.disabled) return "stay";
      button.disabled = true;
      api("/api/projects", { action: "add", path }).then((data) => {
        if (openPop !== el || room !== S.room) return;
        S.projects = data.projects;
        closePop();
        if (addOnly) openAddedProject(data.path);
        else setProject(data.path);
      }).catch((error) => {
        el.querySelector("[role=alert]").textContent = error.message;
        button.disabled = false;
      });
      return "stay";
    },
  }, true);
  const field = el.querySelector("input");
  if (addOnly || !rows) field.focus();
  field.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.isComposing) {
      event.preventDefault();
      el.querySelector("[data-do=add]").click();
    }
  });
}

function setProject(path, confirmed = false) {
  if (S.busy) return;
  if (S.room.kind !== "draft") {
    keep("repo", path);
    return openDraft({ repo: path });
  }
  const draft = S.draft;
  const changed = path !== draft.repo;
  if (!settleLimits()) return;
  if (changed && projectOf(path)?.git === false && (draft.flow || draft.text && !draft.answer)) {
    // Keep an editable plan with its project, checks and limits.
    keep("repo", path);
    return openDraft({ repo: path });
  }
  if (changed && !confirmed && draft.flow && (!draft.automatic || draft.flow.history?.length)) {
    const commands = draft.flow.spec.nodes.filter((n) => n.command).map((n) => n.command);
    sheet("Change project?", projectName(projectOf(path), path),
      `<p>This workflow has custom steps. You can keep its current commands and protected paths, or prepare a new plan using the new project’s settings.</p>
       <div class="st-prose">${esc(commands.join("\n"))}</div>
       <div class="chat-actions"><button class="st-btn" data-do="move-flow" data-path="${esc(path)}">Keep workflow</button>
       <button class="st-btn is-main" data-do="reset-project" data-path="${esc(path)}">New plan</button></div>`, {narrow:true});
    return;
  }
  // Cancel an older intent before changing its project. Its response cannot
  // attach to the new checkout, even if the user changes back while it loads.
  const pending = S.pendingIntent;
  intentTicket++;
  proposing++;
  draft.checking = false;
  draft.proposal = null;
  S.resolving = false;
  S.pendingIntent = "";
  S.drawer = false;
  draft.repo = path;
  draft.repoExplicit = Boolean(path);
  draft.repoCleared = !path;
  draft.rechecked = "";
  keep("repo", path);
  stage.moved = false;
  S.follow = true;
  if (changed) {
    draft.checks = undefined;
    draft.teamSource = null;
    draft.checkSource = "";
    draft.checkHead = "";
    draft.untested = false;
    draft.continues = "";
    draft.earlier = [];
    if (draft.flow && confirmed) {
      draft.automatic = false;
      draft.flow.history = [];
    }
  }
  if (pending && draft.text && pending !== draft.text) {
    // Do not silently apply an in-flight follow-up to another checkout.
    $("input").value = pending;
    hint("Project changed. Check this message before sending it again.");
  }
  if (changed && draft.automatic === "checks" && draft.text && !confirmed) {
    draft.flow = null;
    submit(draft.text, true);
  } else if (changed && draft.automatic === "engineering" && draft.text && !confirmed) {
    if (draft.flow) {
      const { nodes, limits } = draft.flow.spec;
      const model = (kind) => nodes.find((n) => n.kind === kind)?.model || "";
      draft.roleSelections = { agent: model("build"), plan: model("plan"), review: model("review"), limits };
      draft.flow = null;
    }
    submit(draft.text, true);
  } else if (pending && !draft.text && !draft.flow) submit(pending, true);
  else if (draft.flow) checkDraft();
  else propose();
  $("input").focus();
}

function editChecks(anchor) {
  const draft = S.draft;
  const flow = draft.flow;
  if (!flow) return checksPopover(anchor);
  const nodes = flow.spec.nodes.filter((n) => n.command !== undefined);
  if (!nodes.length) {
    setView(true);
    return hint("Add a project test step and connect it to the workflow.");
  }
  const filling = nodes.length === 1 && !nodes[0].command && draft.automatic === flow.mode;
  const fields = filling ? `<label class="st-wfield">One command, or one name=command per line
    <textarea class="st-field is-code" rows="3" name="command" spellcheck="false" placeholder="tests=python3 -m unittest discover -s tests"></textarea></label>
    <p class="st-bad" role="alert"></p>` : nodes.map((n) => `<label class="st-wfield">${esc(n.id)}
    <input class="st-field" name="command" spellcheck="false" value="${esc(n.command)}" placeholder="python3 -m unittest discover -s tests"></label>`).join("");
  const el = popover(anchor, `<b>Test commands</b>${fields}<p>Each command runs separately. Review it before approval.</p>
    <div class="st-prow"><button class="st-btn is-main" data-do="apply">Apply</button><button class="st-btn" data-do="discard">Discard</button></div>`, {
    discard: () => null,
    apply: () => {
      const fields = [...el.querySelectorAll("[name=command]")];
      for (const field of fields) {
        if (!field.value.trim()) {
          field.focus();
          return "stay";
        }
      }
      if (filling) {
        try {
          const next = includeProjectChecks(flow.spec, fields[0].value);
          pushHistory(flow, S.selected);
          flow.spec = next;
        } catch (error) {
          el.querySelector("[role=alert]").textContent = error.message;
          return "stay";
        }
      } else {
        pushHistory(flow, S.selected);
        nodes.forEach((node,i) => { node.command = fields[i].value.trim(); });
      }
      draft.checkHead = "";
      draft.checkSource = "your command";
      if (S.intentCard?.kind === "engineering") S.intentCard = null;
      checkDraft();
    },
  }, true);
  watchCheckEdits(el);
}

function effortPopover(anchor) {
  const draft = S.draft;
  const options = [["", "Each model's own"], ...EFFORTS.map((effort) => [effort.id, effort.name])];
  popover(
    anchor,
    `<b>Effort</b><p>How hard each agent thinks before it acts. Today it is one setting for everyone in a run.</p><div class="st-seg" style="margin-top:10px">${options.map(([id, name]) => `<button class="${draft.effort === id ? "is-on" : ""}" data-do="set" data-id="${id}">${esc(name)}</button>`).join("")}</div>`,
    {
      set: (data) => {
        draft.effort = data.id;
        propose();
      },
    },
    true,
  );
}

function runCommand(text) {
  const [word, ...rest] = text.trim().split(/\s+/);
  const value = rest.join(" ").toLowerCase();
  const mode = sayMode();
  if (mode === "draft" && S.draft.flow && !["/new", "/start"].includes(word)) return hint("Choose a step to edit its model or effort, or use Limits for rounds.");
  const draftOnly = () => {
    if (mode === "draft") return true;
    hint("That is for a room that has not started. Use /new first.");
    return false;
  };
  if (word === "/new") openDraft({});
  else if (["/solo", "/pair", "/team"].includes(word)) draftOnly() && arrange(word.slice(1));
  else if (word === "/rounds") {
    const rounds = Number(value);
    if (!draftOnly()) return;
    if (!Number.isInteger(rounds) || rounds < 1 || rounds > 20) return hint("Rounds is a number from 1 to 20, for example /rounds 3.");
    S.draft.rounds = rounds;
    propose();
  } else if (word === "/effort") {
    if (!draftOnly()) return;
    const names = { light: "low", low: "low", balanced: "medium", medium: "medium", deep: "high", high: "high", default: "" };
    if (!(value in names)) return hint("Effort is light, balanced, deep or default.");
    S.draft.effort = names[value];
    propose();
  } else if (word === "/start") draftOnly() && start();
  else if (word === "/stop") mode === "live" ? stopRun() : hint("Nothing is running here.");
  else if (word === "/keep") mode === "done" ? keepResult() : hint("There is no finished result here to keep.");
  else hint(`There is no ${word} command. Type / to see the ones there are.`);
}

let intentTicket = 0;

function resolveRoleAction(stepId, action) {
  const flow = S.draft?.flow;
  if (!flow?.spec) return;
  const step = flow.spec.nodes.find((n) => n.id === stepId);
  if (!step) return;
  if (action === "edit") {
    setView(true);
    S.selected = "step:" + step.id;
    draw();
    setTimeout(() => $("insb")?.querySelector("[name=instructions], [name=role]")?.focus(), 40);
    return;
  }
  pushHistory(flow, S.selected);
  if (action === "clear") {
    delete step.instructions;
    if (flow.spec.role_decisions) delete flow.spec.role_decisions[step.id];
  } else if (action === "retain") {
    flow.spec.role_decisions ||= {};
    flow.spec.role_decisions[step.id] = "retain";
    if (step.instructions && !step.role) {
      step.role = step.instructions;
      delete step.instructions;
    }
  }
  if (S.intentCard?.kind === "diagnostics") {
    S.intentCard.conflicts = (S.intentCard.conflicts || []).filter((c) => c.step !== stepId);
  }
  checkDraft();
}

function undoFlowEdit() {
  const flow = S.draft?.flow;
  const restored = undoHistory(flow);
  if (!restored) return;
  S.draft.text = flow.spec.task || S.draft.text;
  S.draft.repo = flow.spec.repo || "";
  S.selected = restored.selected || "";
  if (S.intentCard?.kind === "modify") S.intentCard = null;
  checkDraft();
}

function openEvidenceLink(link) {
  if (!link) return;
  const go = () => {
    if (!S.advanced && link.seq && ["tests", "step-evidence"].includes(link.open)) {
      const step = S.run?.steps.find((s) => s.endSeq === link.seq);
      const seq = step?.seq || link.seq;
      const target = [...$("thread").querySelectorAll("[data-event]")].find((el) => el.dataset.event === String(seq));
      if (target) {
        S.follow = false;
        const detail = target.querySelector("details");
        if (detail) detail.open = true;
        target.tabIndex = -1;
        target.focus({preventScroll:true});
        target.scrollIntoView({block: "center"});
        updateFollow();
        return;
      }
    }
    if (link.open === "summary" && S.run?.end?.facts?.length) showSummary();
    else if (link.open === "change") showChange("");
    else if (link.open === "answer") showAnswer({});
    else if (link.open === "tests") {
      const testNode = flatNodes((S.graph?.columns || []).flat()).find((n) => n.kind === "tests");
      if (testNode) {
        setView(true);
        S.selected = testNode.id;
        draw();
      }
    } else if (link.open === "step-evidence") {
      const targetSeat = flatNodes((S.graph?.columns || []).flat()).find((n) => n.kind === "seat" && (n.step === link.target || n.id.endsWith("." + link.target)));
      if (targetSeat) {
        setView(true);
        S.selected = targetSeat.id;
        draw();
      }
    }
  };
  if (link.run && (S.room.kind !== "run" || S.room.name !== link.run)) {
    const keepCard = S.intentCard;
    openRun(link.run).then(() => {
      if (S.room.name !== link.run) return;
      S.intentCard = keepCard;
      paint();
      go();
    });
  } else go();
}

async function submit(override = "", rediscover = false, fromFailure = "", reading = null) {
  const input = $("input");
  const text = override || input.value.trim();
  const mode = sayMode();
  if (!text || S.busy || S.resolving) return;
  if (S.room.kind === "run" && S.run.meta?.spec?.research) return;
  if (mode === "draft" && !override && /^(?:\/research|(?:open |start )?research mode)[.!]?$/i.test(text)) {
    input.value = "";
    paintSlash();
    return showResearch();
  }
  if (!override && /^\/[a-z]+(?:\s|$)/i.test(text)) {
    if (!/^\/(?:solo|pair|team|start|stop|keep|new)$/.test(text) && !/^\/(?:rounds|effort)\s+\S+$/.test(text)) {
      return hint("Enter a slash command on its own, or remove the slash to send a message.", true);
    }
    input.value = "";
    paintSlash();
    runCommand(text);
    draw();
    return;
  }
  const liveRun = mode === "live" ? S.run : null;
  const target = liveRun && sayTarget(S.graph);
  if (liveRun && (!target || S.stopAsked)) return;
  const currentRoom = S.room;
  const draftSnap = mode === "draft" ? S.draft : null;
  if (draftSnap && !settleLimits()) return;
  const ticket = ++intentTicket;
  const beforeEdit = proposing;
  const said = reading?.label || text;
  S.pendingIntent = said;
  S.resolving = true;
  S.expanded = false;
  S.follow = true;
  if (!override) input.value = "";
  paintSlash();
  draw();
  try {
    const decision = await api("/api/intent", {
      text,
      ...(liveRun ? { live_steering: true } : {}),
      ...(fromFailure ? { from_failure: fromFailure } : {}),
      ...(reading ? { reading: reading.reading } : {}),
      conversational: rediscover || !S.advanced || Boolean(liveRun),
      room: currentRoom,
      selected_run: currentRoom.kind === "run" ? currentRoom.name : "",
      models: draftSnap?.models?.length && (!draftSnap.automatic || draftSnap.continues) ? draftSnap.models : readyModels(),
      draft: draftSnap ? {
        text: rediscover ? "" : draftSnap.text,
        repo: draftSnap.repo,
        repo_explicit: Boolean(draftSnap.repoExplicit),
        repo_cleared: draftSnap.repoCleared,
        rediscover: rediscover && draftSnap.automatic === "engineering" ? "engineering" : "",
        replace: draftSnap.editing,
        answer_models: draftSnap.answer ? draftSnap.models : undefined,
        checks: draftSnap.checks,
        ...(!rediscover && draftSnap.automatic ? {} : draftSnap.roleSelections),
        effort: draftSnap.effort,
        efforts: draftSnap.efforts,
        flow: draftSnap.flow ? {
          spec: draftSnap.flow.spec,
          mode: draftSnap.flow.mode,
          saved: draftSnap.flow.saved,
          // The catalogue above includes alternatives. Only selected models size the template.
          models: draftSnap.models || [],
        } : null,
        proposal: rediscover ? null : draftSnap.proposal,
      } : {},
    });
    if (ticket !== intentTicket || currentRoom !== S.room || draftSnap && S.draft !== draftSnap) return;
    S.pendingIntent = "";
    if (liveRun && decision.intent === "steer") {
      await sendSteering(liveRun, target.to, text);
      return;
    }
    S.resolving = false;
    if (draftSnap && (beforeEdit !== proposing || draftSnap.pendingLimits?.dirty)) {
      if (!override) input.value = text;
      return hint("The plan changed while your message was being checked. Review the changes and send it again.", true);
    }
    if (decision.offer_continuation && canContinue(S.run)) return reply(text, decision.models);
    const local = ["conversation", "clarify", "diagnostics"].includes(decision.intent);
    const turns = draftSnap ? draftSnap.turns : S.questions.get(currentRoom.name) || [];
    if ((local || draftSnap) && (!rediscover || local)) {
      const evidence = decision.intent === "conversation";
      const answer = evidence ? decision.answer : local ? decision.question || decision.findings?.join("\n") : "";
      turns.push({ text: said, answer: decision.display || answer, evidence, source: decision.source });
    }
    if (!draftSnap && local) S.questions.set(currentRoom.name, turns);

    if (decision.intent === "conversation" || decision.intent === "clarify") {
      S.intentCard = { kind: decision.intent, ...decision, pendingText: text, to: target?.to };
      draw();
      return;
    }
    if (decision.intent === "diagnostics") {
      S.intentCard = { kind: "diagnostics", ...decision };
      if (S.room.kind === "draft" && S.draft?.flow && decision.conflicts?.length) {
        if (S.draft.proposal) S.draft.proposal.ready = false;
      }
      draw();
      return;
    }

    if (S.room.kind !== "draft" || !S.draft) {
      openDraft({ repo: "" });
      // A short go-ahead can recover an earlier request. Show what will actually run.
      S.draft.turns.push({ text: decision.intent === "engineering" ? decision.spec.task : text });
    }
    const draft = S.draft;
    if (!rediscover) draft.editing = false;
    draft.rechecked = decision.rechecked || "";

    if (decision.intent === "create") {
      const prevHistory = draft.flow?.history || [];
      if (draft.flow?.spec?.nodes?.length) pushHistory(draft.flow, S.selected);
      draft.text = decision.spec.task || "";
      draft.automatic = false;
      S.intentCard = { kind: "create", summary: decision.summary, needsTask: decision.needs_task };
      editFlow(decision.spec, decision.mode || "custom", "", { history: prevHistory });
      return;
    }
    if (decision.intent === "modify") {
      const historyList = draft.flow?.history ? [...draft.flow.history] : [];
      historyList.push(JSON.stringify({ spec: decision.before_spec, selected: S.selected }));
      draft.text = decision.spec.task || draft.text;
      S.intentCard = { kind: "modify", diff: decision.diff };
      editFlow(decision.spec, draft.flow?.mode || "custom", draft.flow?.saved || "", {
        builtin: Boolean(draft.flow?.builtin),
        history: historyList,
        first: draft.flow?.first || 0,
      });
      return;
    }
    if (decision.intent === "engineering" || decision.intent === "checks") {
      // A follow-up can reuse the previous commands. Keep their discovery
      // revision when repeating a diagnostic or turning it into a build.
      const revised = fromFailure || decision.reconfigured;
      const inherited = !revised && draft.flow?.mode === "checks" && draft.checkHead &&
        draft.repo === decision.repo && decision.checks?.source === "your command";
      draft.text = decision.spec.task || text;
      draft.repo = decision.repo || "";
      draft.repoExplicit = Boolean(decision.repo);
      const teamEdit = decision.reconfigured && !decision.from_team_run;
      if (decision.from_team_run) {
        draft.teamSource = {repo: decision.repo, head: decision.checked?.repo_head,
          checkout: decision.checked?.checkout_id, branch: decision.checked?.repo_branch};
      }
      if (!teamEdit) draft.automatic = revised ? false : decision.intent;
      if (!inherited && !teamEdit) {
        draft.checkSource = decision.checks?.source || "";
        draft.checkHead = !revised && draft.checkSource !== "your command" ? decision.checked?.repo_head : "";
      }
      S.intentCard = decision.intent === "engineering" && (!decision.repo || decision.prerequisites?.length && decision.checks?.lines?.length)
        ? { kind: "engineering", question: decision.question, prerequisites: decision.prerequisites, projects: decision.projects }
        : null;
      editFlow(decision.spec, decision.intent, "", { builtin: true });
      return;
    }

    // A read-only proposal is still bound, previewed and explicitly approved.
    if (decision.answer === true) {
      // A read-only request supersedes any editable proposal, including
      // its pending model, commands and launch revision.
      const continued = draft.continues && draft.repo === decision.cwd;
      const models = decision.models || (continued || draft.answer ? draft.models : undefined);
      const effort = draft.answer && (!decision.models || decision.models.every((model) =>
        draft.models?.includes(model))) ? draft.effort : "";
      const earlier = continued ? draft.earlier : [];
      const repo = decision.cwd || "";
      Object.assign(draft, blankDraft({ repo, models, effort, answer: true,
        continues: continued ? draft.continues : "", earlier,
        team: models?.length > 1 ? "pair" : "solo" }), {
          turns: draft.turns, automatic: true, repoCleared: draft.repoCleared && !repo,
          editing: draft.editing,
        });
      S.selected = "";
      clearStage();
    }
    if (decision.detached_repo) {
      draft.repo = "";
      draft.repoExplicit = false;
      hint("This question will be sent without project access.");
    }
    S.intentCard = null;
    draft.text = decision.text || text;
    await (draft.flow ? checkDraft() : propose());
  } catch (error) {
    if (ticket !== intentTicket) return;
    if (rediscover && S.draft) {
      S.draft.proposal = null;
      S.draft.error = error.message;
    }
    if (!input.value) input.value = text;
    hint(error.message, true);
  } finally {
    if (ticket === intentTicket) {
      S.resolving = false;
      S.pendingIntent = "";
      draw();
    }
  }
}

function reply(text, selected) {
  const run = S.run;
  if (!canContinue(run)) return;
  const models = selected?.length ? selected : run.meta.models || [...run.agents.values()].map((agent) =>
    [agent.provider, agent.model].filter(Boolean).join(":"));
  openDraft({
    text, models, team: models.length > 1 ? "pair" : "solo",
    answer: true, repo: run.meta.cwd || "", continues: run.name, earlier: [...S.earlier, run],
  });
}

function previewOriginal(name) {
  const run = S.run;
  if (S.room.kind !== "run" || name !== run?.name || !run.canPlan ||
      !run.end?.ok || run.end.stopped || isLive() || S.resolving || S.busy) return;
  if ($("input").value.trim()) return hint("Send or clear your follow-up before opening the original request.");
  return submit(run.meta.question.trim());
}

function againFrom(name) {
  if (summaryOf(name)?.research || (name === S.run?.name && S.run?.meta?.spec?.research)) return showResearch();
  if (!S.advanced && S.run?.canPlan && S.run.end?.ok) return previewOriginal(name);
  const summary = summaryOf(name);
  const task = withdrawn(S.run?.meta?.task || S.run?.meta?.question);
  const spec = S.run?.meta?.spec;
  openDraft({ text: task || (summary ? summary.title : ""), repo: summary?.project?.path || "", answer: S.run?.mode === "ask" });
  if (spec?.nodes) editFlow({ ...structuredClone(spec), task: task || withdrawn(spec.task) }, "custom");
}

const stage = new Stage(root, {
  select(id, el) {
    const node = findNode(S.graph, id);
    if (!node) {
      S.selected = "";
      closePop();
      draw();
      return;
    }
    if (node.kind === "empty") return pickFor(el, node.slot, "", false);
    if (node.kind === "plan") return sheet("The plan", "written before anyone started", `<div class="st-prose">${esc(node.text.trim())}</div>`, { narrow: true });
    if (node.kind === "you") return node.text ? sheet("What you asked", "", `<div class="st-prose">${esc(node.text)}</div>`, { narrow: true }) : $("input").focus();
    if (node.kind === "answer") return node.state === "open" ? null : showAnswer(node);
    if (["result", "note"].includes(node.kind)) return null;
    S.selected = S.selected === id ? "" : id;
    draw();
    return null;
  },
  act(name, data, el) {
    if (name === "fold") {
      if (S.folded.has(data.id)) S.folded.delete(data.id);
      else S.folded.add(data.id);
      draw();
    } else if (name === "keep") keepResult(data.run, data.revision);
    else if (name === "change") showChange(data.take);
    else if (name === "open-earlier") {
      const earlier = findNode(S.graph, "earlier");
      if (earlier && summaryOf(earlier.run)) openRun(earlier.run);
    } else if (name === "stop-take") stopTake(el, data.take);
    else if (name === "rounds") roundsPopover(el);
    else if (name === "checks") checksPopover(el);
    else if (name === "untested") {
      S.draft.untested = true;
      propose();
    } else if (name === "clear-role") resolveRoleAction(data.step, "clear");
    else if (name === "retain-role") resolveRoleAction(data.step, "retain");
    else if (name === "edit-role") resolveRoleAction(data.step, "edit");
  },
  zoomed(k) {
    const pc = root.querySelector(".st-pc");
    if (pc) pc.textContent = `${Math.round(k * 100)}%`;
  },
  beginMoveStep() {
    if (S.room.kind === "draft" && S.draft?.flow) {
      pushHistory(S.draft.flow, S.selected);
    }
  },
  moveStep(boxId, x, y, commit) {
    if (S.room.kind !== "draft" || !S.draft?.flow) return;
    const stepId = String(boxId || "").replace(/^step:/, "");
    if (!moveStepPosition(S.draft.flow.spec, stepId, x, y)) return;
    paint({ keepView: true });
    if (commit) checkDraft();
  },
  connectSteps(fromBoxId, toBoxId) {
    if (S.room.kind !== "draft" || !S.draft?.flow) return;
    const spec = S.draft.flow.spec;
    const fromId = String(fromBoxId || "").replace(/^step:/, "");
    const toId = String(toBoxId || "").replace(/^step:/, "");
    const sourceStep = spec.nodes.find((node) => node.id === fromId);
    const targetStep = spec.nodes.find((node) => node.id === toId);
    if (!sourceStep || !targetStep || sourceStep === targetStep) return;
    pushHistory(S.draft.flow, S.selected);
    connect(spec, sourceStep, targetStep.id);
    S.selected = "step:" + sourceStep.id;
    checkDraft();
  },
});

// ---------------------------------------------------------------- wiring

function editedStep() {
  if (S.room.kind !== "draft" || !S.draft.flow) return null;
  return S.draft.flow.spec.nodes.find((step) => "step:" + step.id === S.selected);
}

function addStepPopover(anchor) {
  const after = editedStep()?.id || "";
  const rows = Object.entries(KINDS).map(([kind, text]) => `<button class="st-opt" data-do="add-kind" data-kind="${kind}"><span><b>${esc(text)}</b><small>${kind}</small></span></button>`).join("");
  popover(anchor, `<h4>${after ? "Insert after " + esc(after) : "Add a step at the end"}</h4>${rows}`, {
    "add-kind": ({ kind }) => {
      pushHistory(S.draft.flow, S.selected);
      const step = addStep(S.draft.flow.spec, kind, defaultModel(), after);
      S.selected = "step:" + step.id;
      checkDraft();
    },
  });
}

function stepAction(action, index) {
  const step = editedStep();
  if (!step) return;
  const spec = S.draft.flow.spec;
  pushHistory(S.draft.flow, S.selected);
  if (action === "remove-step") {
    removeStep(spec, step.id);
    S.selected = "";
  } else if (action === "remove-edge") spec.edges.splice(index, 1);
  else if (action === "add-rule") (step.escalate ||= []).push({ after: 1 });
  else if (action === "remove-rule") step.escalate.splice(index, 1);
  else if (action === "add-workers" || action === "add-models") {
    const key = action.slice(4);
    (step[key] ||= []).push(step.model);
  } else if (action === "remove-workers" || action === "remove-models") step[action.slice(7)].splice(index, 1);
  else return;
  checkDraft();
}

$("insb").addEventListener("change", (event) => {
  const step = editedStep();
  if (!step) return;
  const spec = S.draft.flow.spec;
  pushHistory(S.draft.flow, S.selected);
  const { name, value, type, dataset, checked } = event.target;
  const target = dataset.edge != null ? spec.edges[dataset.edge] : dataset.rule != null ? step.escalate[dataset.rule] : step;
  if (name === "id") {
    try {
      renameStep(spec, step, value.trim());
      S.selected = "step:" + step.id;
    } catch (error) {
      S.draft.flow.history?.pop();
      event.target.value = step.id;
      return hint(error.message, true);
    }
  } else if (name === "connect") connect(spec, step, value);
  else if (name === "verdict") {
    if (value === "command") {
      for (const key of ["model", "effort", "escalate", "access", "instructions", "role"]) delete step[key];
      step.command = "";
    } else {
      delete step.command;
      step.model = defaultModel();
    }
  } else if (dataset.index != null) step[name][dataset.index] = value;
  else if (type === "checkbox") target[name] = checked;
  else if (!value && name !== "command") delete target[name];
  else if (name === "layers") target.layers = value.trim().split(/[,\s]+/).map(Number);
  else if (type === "number") target[name] = Number(value);
  else {
    target[name] = value;
    if (name === "command") {
      S.draft.checkHead = "";
      S.draft.checkSource = "your command";
    }
    if (name === "instructions" && spec.role_decisions?.[step.id]) spec.role_decisions[step.id] = "edited";
    if (name === "model" && target.effort && !effortsOf(value).some((one) => one.id === target.effort)) delete target.effort;
  }
  checkDraft();
});

S.stripWish = keep("chatSidebar");
$("mark").innerHTML = stageMark;
$("sidebtn").innerHTML = $("collapse").innerHTML = ICON.sidebar;
$("histbtn").insertAdjacentHTML("afterbegin", ICON.search);
$("zoom").innerHTML = `<button data-do="zoom-out" aria-label="Zoom out">${ICON.minus}</button><span class="st-pc">100%</span><button data-do="zoom-in" aria-label="Zoom in">${ICON.plus}</button><span class="st-sep"></span><button data-do="fit">Fit</button>`;
$("newbtn").insertAdjacentHTML("afterbegin", ICON.compose);
$("researchbtn").insertAdjacentHTML("afterbegin", ICON.everyone);
$("thread").addEventListener("scroll", updateFollow);

// Capture before the graph, composer or toolbar can act on the old commands.
for (const type of ["pointerdown", "click", "contextmenu", "keydown", "submit"]) {
  root.addEventListener(type, (event) => {
    if (!editingChecks() || openPop.contains(event.target) || event.key === "Escape") return;
    event.preventDefault();
    event.stopPropagation();
    hint("Apply your test commands or discard them with Escape.", true);
    openPop.querySelector("input, textarea").focus();
  }, true);
}

root.addEventListener("click", (event) => {
  const button = event.target.closest("[data-do]");
  const outside = openPop && !event.target.closest(".st-pop");
  const keepLimitsPop = openPop?.dataset.pop === "limits" && button?.dataset.do === "validate";
  if (outside && !keepLimitsPop) {
    if (openPop.dataset.pop === "limits" && S.draft?.pendingLimits?.dirty) {
      const result = applyPendingLimits(openPop);
      if (!result.ok) {
        event.preventDefault();
        openPop.querySelector("[data-el=limerr]").textContent = result.error;
        return;
      }
      checkDraft();
    }
    closePop();
  }
  if (!button || button.closest(".st-pop")) return;
  const action = button.dataset.do;
  if (action === "view") return setView(!S.advanced);
  if (action === "research") return showResearch();
  if (action === "agent-logs") return showAgentLogs();
  if (action === "research-tab" && S.run?.meta?.spec?.research) {
    S.run.researchFilter = button.dataset.name;
    S.follow = false;
    $("thread").scrollTop = 0;
    draw();
    return;
  }
  if (["start", "queue", "prepare"].includes(S.busy) && S.room.kind === "draft" &&
      !["sidebar", "latest", "history", "close-sheet", "open-run"].includes(action)) return;
  if (action === "latest") {
    S.follow = true;
    $("thread").scrollTop = $("thread").scrollHeight;
    return updateFollow();
  }
  if (action === "expand") {
    S.expanded = !S.expanded;
    $("input").focus();
    return draw();
  }
  if (action === "confirm-direct") {
    closeSheet();
    const { text, repo } = S.draft;
    const pending = $("input").value;
    openDraft({ text, repo });
    $("input").value = pending;
    return arrange(button.dataset.style, true);
  }
  if (action === "select-project") return setProject(button.dataset.path);
  if (action === "add-project") return hasNativePicker() ? openNativeProject() : projectPopover(button, true);
  if (action === "edit-checks") return editChecks(button);
  if (action === "cancel-edit") return cancelEdit();
  if (action === "edit-request" || action === "revise") {
    if (S.room.kind !== "draft" || S.busy || S.resolving || $("input").value) return;
    if (action === "edit-request") S.draft.editing = true;
    $("input").value = action === "edit-request" ? S.draft.text : S.intentCard.pendingText;
    $("input").focus();
    $("input").select();
    return draw();
  }
  if (action === "move-flow" || action === "reset-project") {
    closeSheet();
    if (action === "reset-project") {
      const { text, automatic } = S.draft;
      const unsent = $("input").value;
      openDraft({repo: button.dataset.path});
      S.draft.repoCleared = !button.dataset.path;
      S.draft.automatic = automatic;
      $("input").value = unsent;
      keep("repo", S.draft.repo);
      if (text) submit(text, true);
    } else setProject(button.dataset.path, true);
    return;
  }
  if (["preview-local", "preview-fix", "preview-recovery", "preview-owner", "plan-again"].includes(action)) {
    const run = S.run;
    if (S.room.kind !== "run" || button.dataset.run !== run?.name || run.end?.state !== "failed" ||
        isLive() || S.resolving || S.busy || S.advanced) return;
    if ($("input").value.trim()) return hint("Send or clear your follow-up before opening a new plan.");
    if (action === "preview-recovery") return submit("Preview recovery", false, "team");
    if (action === "preview-owner") return submit("Allow for one run", false, "owner");
    if (action === "plan-again") return submit("Open a new plan", false, "again");
    const local = action === "preview-local";
    return submit(local ? "Preview local task" : "Preview a fix", false, local ? "local" : "fix");
  }
  if (action === "plan-work") return previewOriginal(button.dataset.run);
  if (action === "new-here") {
    const text = $("input").value;
    $("input").value = "";
    openDraft({ repo: summaryOf(S.room.name)?.project?.path || "" });
    $("input").value = text;
    draw();
    return;
  }
  if (action === "answer") return showAnswer({});
  if (action === "pause") return pauseRun();
  if (action === "close-sheet") {
    if (event.target === button || button.classList.contains("st-x")) closeSheet();
    return;
  }
  if (action === "pin") {
    const run = summaryOf(button.dataset.name);
    if (run) mark(run.name, { pinned: !run.pinned });
    return;
  }
  if (action === "session-menu") return sessionMenu(button, button.dataset.name);
  if (action === "new") openDraft({});
  else if (action === "open-draft") openDraft(undefined, button.dataset.id);
  else if (action === "open-run") {
    S.hist.open = false;
    openRun(button.dataset.name);
  } else if (action === "history") {
    S.hist.open = !S.hist.open;
    draw();
  } else if (action === "hist-fold") {
    const key = button.dataset.key;
    if (S.hist.folded.has(key)) S.hist.folded.delete(key);
    else S.hist.folded.add(key);
    draw();
  } else if (action === "hist-archived") {
    S.hist.archived = !S.hist.archived;
    draw();
  } else if (action === "sidebar") toggleStrip();
  else if (action === "rename-open") renamePopover(button, S.room.name);
  else if (action === "add-seat") pickFor(button, button.dataset.slot, "", false);
  else if (action === "start" || action === "start-on-battery") {
    if (S.draft?.proposal?.revision === button.dataset.revision) start(action === "start-on-battery");
  } else if (action === "enqueue") {
    if ($("input").value.trim()) {
      submit().then(() => hint("Proposal updated. Review the steps and press Add to queue."));
    } else enqueue();
  } else if (action === "open-queue") showQueue();
  else if (action === "open-usage") showUsage(S.usageDays);
  else if (action === "open-evals") showEvals();
  else if (action === "queue-act") runQueueAction({ action: button.dataset.qact });
  else if (action === "queue-move") runQueueAction({ action: "move", id: button.dataset.id, steps: Number(button.dataset.steps) });
  else if (action === "queue-remove") runQueueAction({ action: "remove", id: button.dataset.id });
  else if (action === "queue-open") {
    closeSheet();
    openRun(button.dataset.run);
  } else if (action === "usage-days") showUsage(Number(button.dataset.days), false);
  else if (action === "copy-cmd") {
    const cmd = button.dataset.cmd || "";
    navigator.clipboard?.writeText(cmd).then(() => {
      const prev = button.textContent;
      button.textContent = "Copied";
      setTimeout(() => { button.textContent = prev; }, 1200);
    }).catch(() => hint(cmd));
  }
  else if (action === "mode") chooseMode(button.dataset.mode);
  else if (action === "prepare") prepareFlow(button.dataset.name, button.closest(".st-sheet"));
  else if (action === "browse-sheet-repo") openNativeProject();
  else if (action === "add-step") addStepPopover(button);
  else if (action === "undo-flow") undoFlowEdit();
  else if (action === "role-clear") resolveRoleAction(button.dataset.step, "clear");
  else if (action === "role-retain") resolveRoleAction(button.dataset.step, "retain");
  else if (action === "role-edit") resolveRoleAction(button.dataset.step, "edit");
  else if (action === "dismiss-icard") {
    S.intentCard = null;
    draw();
  }
  else if (action === "approve-smoke") {
    const smoke = S.intentCard?.smoke_test?.spec;
    if (smoke) {
      openDraft({ text: smoke.task, repo: "" });
      S.draft.repoExplicit = false;
      S.intentCard = null;
      editFlow(structuredClone(smoke), "custom", "");
      hint("Disposable smoke test prepared with call ceiling. Review and press Start to run.");
    }
  }
  else if (action === "evidence-link") openEvidenceLink(S.intentCard?.links?.[Number(button.dataset.index)]);
  else if (action === "continue-ask") {
    const q = button.dataset.text || "";
    S.intentCard = null;
    if (q) reply(q);
  }
  else if (action === "pick-intent-repo") setProject(button.dataset.path);
  else if (action === "clarify-choice") {
    const choice = S.intentCard?.choices?.[Number(button.dataset.index)];
    const pendingText = S.intentCard?.pendingText || "";
    const to = S.intentCard?.to;
    if (choice?.act === "preview-local") {
      if (S.room.kind !== "draft" || S.draft?.repo !== choice.path || S.draft.text ||
          S.draft.flow || S.resolving || S.busy || S.advanced) return;
      if ($("input").value.trim()) return hint("Send or clear your draft before opening this preview.");
      S.intentCard = null;
      return submit(choice.text);
    }
    if (choice?.act === "reading" || choice?.act === "owner") {
      if (S.resolving || S.busy) return;
      if ($("input").value.trim()) return hint("Send or clear your draft before choosing.");
      S.intentCard = null;
      return choice.act === "owner" ? submit(choice.label, false, "owner") : submit(pendingText, false, "", choice);
    }
    S.intentCard = null;
    if (!choice || choice.act === "dismiss") draw();
    else if (choice.act === "inspect-last" && choice.run) openRun(choice.run);
    else if (choice.act === "choose-repo" && choice.path) {
      openDraft({ repo: choice.path });
      $("input").value = pendingText;
      hint("Describe the change you want in this project.");
    } else if (choice.act === "send-note") sendSteering(S.run, to, pendingText).then(draw);
    else if (choice.act === "mode-engineering") chooseMode("engineering");
    else if (choice.act === "mode-swarm") chooseMode("swarm");
    else if (choice.act === "load-flow") workflowPicker($("actions")?.querySelector("[data-do=load-flow]") || button);
  }
  else if (action === "limits") limitsPopover(button);
  else if (action === "resume" && S.run?.meta?.spec?.research) resumeRun(S.run.name);
  else if (action === "resume") limitsPopover(button, true);
  else if (action === "summary") showSummary();
  else if (action === "save-flow") saveFlow(button);
  else if (action === "load-flow") workflowPicker(button);
  else if (action === "validate") {
    if (S.draft?.pendingLimits?.dirty) {
      const limPop = openPop?.dataset.pop === "limits" ? openPop : null;
      const applied = applyPendingLimits(limPop);
      if (!applied.ok) {
        if (limPop) limPop.querySelector("[data-el=limerr]").textContent = applied.error;
        else hint(applied.error, true);
        return;
      }
      if (limPop) closePop();
    }
    checkDraft().then((proposal) => {
      if (proposal) hint("Workflow structure and limits are valid. No commands or models were run.");
      else if (S.draft?.error) hint(S.draft.error, true);
    });
  }
  else if (button.closest(".st-ins") && /^(add|remove)-/.test(action)) stepAction(action, Number(button.dataset.index));
  else if (action === "again") againFrom(S.room.name);
  else if (action === "keep") keepResult(button.dataset.run, button.dataset.revision);
  else if (action === "approve-scope") keepResult(button.dataset.run, button.dataset.revision, true);
  else if (action === "change") showChange(button.dataset.take);
  else if (action === "check-models") showModels(Array.from($("sheet").querySelectorAll("[name=probe]:checked"), (field) => field.value));
  else if (action === "project") projectPopover(button);
  else if (action === "checks") checksPopover(button);
  else if (action === "arrange") arrange(button.dataset.style);
  else if (action === "zoom-in") stage.zoomBy(1.25);
  else if (action === "zoom-out") stage.zoomBy(0.8);
  else if (action === "fit") stage.fitAll(false);
  else if (action === "deselect") {
    S.selected = "";
    draw();
  } else if (action === "select") {
    S.selected = button.dataset.id;
    draw();
  } else if (action === "assign") assign(button.dataset.slot, button.dataset.model);
  else if (action === "seat-effort") {
    if (button.dataset.id) S.draft.efforts[button.dataset.seat] = button.dataset.id;
    else delete S.draft.efforts[button.dataset.seat];
    propose();
  } else if (action === "live-effort") tell(button.dataset.seat, "effort", button.dataset.id);
  else if (action === "stop-take") stopTake(button, button.dataset.take);
  else if (action === "density") {
    if (button.dataset.mode) S.density.set(button.dataset.id, button.dataset.mode);
    else S.density.delete(button.dataset.id);
    draw();
  } else if (action === "asked") {
    const node = findNode(S.graph, S.selected);
    const agent = node && S.run.agents.get(node.runs[node.runs.length - 1]);
    if (agent) sheet(`What ${node.who.short} was asked`, "exactly as it was sent", `<div class="st-prose">${esc(agent.task)}</div>`, { narrow: true });
  } else if (action === "stop" && S.run?.meta?.spec?.research) {
    popover(button, '<b>End this session?</b><p>Published entries stay in history. Pause instead if you want to resume.</p><div class="st-prow"><button class="st-btn is-stop" data-do="yes">Stop</button><button class="st-btn" data-do="no">Carry on</button></div>', { yes: () => stopRun(), no: () => null });
  } else if (action === "stop") {
    popover(button, '<b>Stop everything?</b><p>Agents stop where they are. What they have committed so far stays on its branch.</p><div class="st-prow"><button class="st-btn is-stop" data-do="yes">Stop</button><button class="st-btn" data-do="no">Carry on</button></div>', { yes: () => stopRun(), no: () => null });
  } else if (action === "more") {
    const here = S.room.kind === "run" ? summaryOf(S.room.name) : null;
    const session = here ? `<button data-do="pin">${here.pinned ? "Unpin from the sidebar" : "Pin to the sidebar"}</button><button data-do="group">${here.group ? "Move to another group…" : "Put in a group…"}</button><button data-do="archive">${here.archived ? "Unarchive" : "Archive"}</button>` : "";
    const folder = S.room.kind === "run" ? '<button data-do="folder">Show this run\'s folder</button>' : "";
    const effort = S.advanced && S.room.kind === "draft" && !S.draft.flow ? `<button data-do="effort">Effort for everyone: ${esc(effortName(S.draft.effort) || "each model's own")}…</button>` : "";
    const repo = S.room.kind === "draft" ? S.draft.repo : here?.project?.path || S.run.meta?.repo;
    const projFolder = repo ? '<button data-do="proj-folder">Open project folder</button>' : "";
    const context = S.advanced && repo ? '<button data-do="context">Shared project context…</button>' : "";
    const qInfo = summarizeQueue(S.queue);
    const qBadge = qInfo.active ? ` (${qInfo.active})` : qInfo.held ? " (held)" : "";
    const models = S.advanced ? '<button data-do="models">Check which models answer…</button>' : "";
    const current = S.room.kind === "draft" ? S.draft : null;
    const discard = current && !S.busy && !S.resolving &&
      (current.text || current.flow || current.turns.length || $("input").value.trim()) ?
      '<button data-do="discard">Discard draft…</button>' : "";
    const again = here && !isLive() ? (here.research ?
      '<button data-do="again">New Research session…</button>' : '<button data-do="again">Use this request again</button>') : "";
    popover(button, `<div class="st-menu">${again}${discard}${effort}${session}${folder}${projFolder}${context}<button data-do="queue">Queue${esc(qBadge)}…</button><button data-do="usage">Usage & totals…</button><button data-do="evals">Evals…</button>${models}<button data-do="notyet">What does not work yet</button></div>`, {
      again: () => againFrom(here.name),
      discard: () => {
        popover(button, `<b>Discard this draft?</b>
          <p>The request and unsent text will be lost. Saved conversations and other drafts stay in place.</p>
          <div class="st-prow"><button class="st-btn" data-do="cancel">Keep editing</button>
            <button class="st-btn is-stop" data-do="confirm">Discard draft</button></div>`, {
          cancel: () => $("input").focus(),
          confirm: () => {
            if (S.room.kind !== "draft" || !current || S.draft !== current || S.busy) return;
            S.draft = null;
            openDraft({repo:current.repo});
          },
        });
        return "stay";
      },
      context: () => showContext(repo),
      effort: () => {
        setTimeout(() => effortPopover(button), 0);
      },
      pin: () => mark(here.name, { pinned: !here.pinned }),
      group: () => {
        setTimeout(() => groupPopover(button, here.name), 0);
      },
      archive: () => mark(here.name, { archived: !here.archived }),
      folder: () => api("/api/open", { run: S.room.name }).catch((error) => hint(error.message, true)),
      "proj-folder": () => api("/api/open", { project: repo }).catch((error) => hint(error.message, true)),
      queue: () => showQueue(),
      usage: () => showUsage(S.usageDays),
      evals: () => showEvals(),
      notyet: () => showNotYet(),
      models: () => showModels(),
    });
  } else if (action === "slash") {
    $("input").value = `${button.dataset.command.split(" ")[0]} `;
    $("input").focus();
    paintSlash();
  }
});

$("say").addEventListener("submit", (event) => {
  event.preventDefault();
  submit();
});
function cancelEdit() {
  if (S.room.kind !== "draft" || S.resolving || !S.draft?.editing) return;
  S.draft.editing = false;
  $("input").value = "";
  $("input").focus();
  paintSlash();
  draw();
}

$("input").addEventListener("input", () => {
  hint("");
  paintSlash();
  updateApproval();
});
$("input").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault();
    submit();
  }
});
function toggleStrip() {
  if (S.advanced || window.innerWidth <= 760) S.drawer = !S.drawer;
  else {
    S.stripWish = S.strip ? "off" : "on";
    keep("chatSidebar", S.stripWish);
  }
  draw();
}

document.addEventListener("keydown", (event) => {
  if (editingChecks() && event.key !== "Escape") return;
  if ((event.metaKey || event.ctrlKey) && event.key === "\\") {
    event.preventDefault();
    toggleStrip();
    return;
  }
  if ((event.metaKey || event.ctrlKey) && !event.shiftKey && event.key.toLowerCase() === "z") {
    const tag = document.activeElement?.tagName;
    if (tag !== "INPUT" && tag !== "TEXTAREA" && S.room.kind === "draft" && S.draft?.flow?.history?.length) {
      event.preventDefault();
      undoFlowEdit();
      return;
    }
  }
  if (event.key === "Tab" && $("sheet").firstChild) {
    const items = [...$("sheet").querySelectorAll("input:enabled, button:enabled, textarea:enabled, select:enabled, summary")].filter((el) => el.getClientRects().length);
    const start = event.shiftKey ? items.at(-1) : items[0];
    const end = event.shiftKey ? items[0] : items.at(-1);
    if (start && (document.activeElement === end || !$("sheet").contains(document.activeElement))) {
      event.preventDefault();
      start.focus();
    }
  }
  if (event.key !== "Escape") return;
  if ($("sheet").firstChild) closeSheet();
  else if (openPop?.dataset.pop === "limits" && S.draft?.pendingLimits?.invalid) {
    const {error} = applyPendingLimits(openPop);
    openPop.querySelector("[data-el=limerr]").textContent = error;
  } else if (openPop) closePop();
  else if (S.hist.open) {
    S.hist.open = false;
    draw();
  } else if (S.drawer) {
    S.drawer = false;
    draw();
  } else if (S.expanded) {
    S.expanded = false;
    draw();
  } else if (S.room.kind === "draft" && S.draft?.editing) cancelEdit();
  else if (S.selected) {
    S.selected = "";
    draw();
  }
});
root.addEventListener("contextmenu", (event) => {
  const pile = event.target.closest(".st-hrow[data-name]");
  if (!pile) return;
  event.preventDefault();
  sessionMenu(pile, pile.dataset.name);
});
// The picture always follows the window.
window.addEventListener("resize", () => {
  S.frame = "";
  draw();
});

// Picking a model up from the bench: drop it on a seat to change who sits there, or anywhere
// else to add it. A plain click adds it too, so nothing depends on dragging.
$("bench").addEventListener("pointerdown", (event) => {
  const chip = event.target.closest(".st-bav");
  if (!chip || chip.classList.contains("is-off") || S.room.kind !== "draft") return;
  const model = chip.dataset.model;
  const from = { x: event.clientX, y: event.clientY };
  let ghost = null;
  const move = (moved) => {
    if (!ghost && Math.hypot(moved.clientX - from.x, moved.clientY - from.y) < 6) return;
    if (!ghost) {
      ghost = document.createElement("div");
      ghost.className = "st-ghost";
      ghost.innerHTML = avatar(person(model), 34);
      $("over").appendChild(ghost);
    }
    const box = root.getBoundingClientRect();
    ghost.style.left = `${moved.clientX - box.left}px`;
    ghost.style.top = `${moved.clientY - box.top}px`;
    const under = stage.hit(moved.clientX, moved.clientY);
    const node = under && findNode(S.graph, under.id);
    stage.mark(node && (node.kind === "seat" || node.kind === "empty") ? node.id : "");
  };
  const up = (released) => {
    window.removeEventListener("pointermove", move);
    window.removeEventListener("pointerup", up);
    stage.mark("");
    const dragged = Boolean(ghost);
    if (ghost) ghost.remove();
    const under = dragged ? stage.hit(released.clientX, released.clientY) : null;
    const node = under && findNode(S.graph, under.id);
    const seats = (S.graph && S.graph.seats) || [];
    if (node && node.kind === "seat" && node.slot) assign(node.slot, model);
    else if (!dragged && seats.length === 1 && seats[0].slot) assign(seats[0].slot, model); // one agent: this is who
    else if (dragged) addModel(model); // dropped on the open stage: one more joins
    else hint("Drag it onto the seat it should take, or onto the open stage to add it.");
  };
  window.addEventListener("pointermove", move);
  window.addEventListener("pointerup", up);
});

function addModel(model) {
  const request = explicit();
  if (!request) return;
  if (request.mode === "build") assign("agent:new", model);
  else if (request.mode === "ask") assign("ask:new", model);
  else assign("layer:1", model);
}

function openFromHash() {
  const wanted = decodeURIComponent(location.hash.slice(1));
  if (!wanted) return false;
  if (wanted === "queue") {
    showQueue();
    return true;
  }
  if (wanted === "usage") {
    showUsage(S.usageDays);
    return true;
  }
  if (wanted === "evals") {
    showEvals();
    return true;
  }
  if (wanted === "models") {
    showModels();
    return true;
  }
  if (wanted === "history") {
    S.hist.open = true;
    draw();
    return true;
  }
  const runName = wanted.startsWith("run/") ? wanted.slice(4) : wanted;
  if (runName && summaryOf(runName)) {
    openRun(runName);
    return true;
  }
  return false;
}

window.addEventListener("hashchange", () => !editingChecks() && openFromHash());

async function boot() {
  const savedDays = keep("usageDays");
  if (savedDays !== null && savedDays !== "") S.usageDays = Number(savedDays) || 0;
  api("/api/version").then(({ commit, dirty }) => {
    $("version").textContent = commit + (dirty ? " · modified" : "");
  }).catch(() => { $("version").textContent = "Revision unknown"; });
  await Promise.all([refreshRuns(), refreshLists()]);
  const hash = location.hash;
  openDraft({});
  if (hash) {
    history.replaceState(null, "", location.pathname + hash);
    openFromHash();
  }
  setInterval(async () => {
    await refreshRuns();
    if (!S.run?.polling) draw();
  }, 2500);
  // Keep reading while the run is alive, and a little after the server says it is not: the
  // last events of a run can be written just after its process is seen to have gone.
  let after = 0;
  setInterval(() => {
    if (S.room.kind !== "run" || S.run.end) {
      after = 0;
      return;
    }
    if (isLive() || !S.run.meta) after = 0;
    else if ((after += 1) > 4) return;
    pollEvents();
  }, 700);
  setInterval(refreshLists, 30000);
  if (hasNativePicker()) {
    window.addEventListener("stage-open-folder", (event) => openNativeProject(event.detail));
    // Finder can launch the app with a folder before the page has loaded.
    window.webkit.messageHandlers.native.postMessage({ command: "ready" }).catch(() => {});
  }
}

boot();
