// The stage, connected to the engine. This file holds what is open (a run, or a room where a
// new piece of work is being put together), asks the local server for what it needs and turns
// every action on screen into one of the server's routes. Nothing here pretends: a control
// that is drawn calls a route that exists.

import { contextUsage, createRun, draftRun, feedAll, flatNodes, graphOf, transcript } from "./graph.mjs";
import { queueSheetHTML, summarizeQueue, terminalDiffHTML, usageSheetHTML } from "./panels.mjs";
import { EFFORTS, effortName, money, person, plural, seconds } from "./people.mjs";
import { ICON, Stage, avatar, esc } from "./view.mjs";
import {
  KINDS,
  LIMITS,
  addStep,
  commitPendingLimits,
  composerGraph,
  connect,
  flowProposal,
  inspector,
  limitsHTML,
  moveStepPosition,
  pushHistory,
  removeStep,
  renameStep,
  template,
  undoHistory,
} from "./composer.mjs";

const root = document.getElementById("stage");
const $ = (name) => root.querySelector(`[data-el=${name}]`);
const HEADERS = { "Content-Type": "application/json", "X-Team-Watch": "1" };

const S = {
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
  selected: "",
  folded: new Set(),
  density: new Map(),
  changes: new Map(), // run name -> what /api/diff said about its result
  said: [], // the open run's inbox: what has been told to it while it works
  strip: true, // the sidebar is showing (worked out in paint from what there is to show)
  stripWish: "", // "on" or "off" once the person has chosen; otherwise it shows when it has something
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
function hint(text, bad = false) {
  const over = $("over");
  over.querySelector(".st-hint")?.remove();
  if (!text) return;
  const el = document.createElement("div");
  el.className = `st-hint st-glass${bad ? " is-bad" : ""}`;
  el.style.cssText = "left:50%;top:64px;transform:translate(-50%,0);animation:st-pop .2s ease";
  el.textContent = text;
  over.appendChild(el);
  clearTimeout(hintTimer);
  hintTimer = setTimeout(() => el.remove(), bad ? 9000 : 3200);
  el.addEventListener("click", () => el.remove());
}

let openPop = null;
function closePop() {
  if (openPop) openPop.remove();
  openPop = null;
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
  const size = el.getBoundingClientRect();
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

function closeSheet() {
  $("sheet").innerHTML = "";
}

function sheet(title, sub, body, { narrow = false, actions = "" } = {}) {
  $("sheet").innerHTML = `<div class="st-sheetwrap" data-do="close-sheet"><div class="st-sheet${narrow ? " is-narrow" : ""}" role="dialog" aria-label="${esc(title)}">
    <div class="st-sh"><h3>${esc(title)}<small>${esc(sub)}</small></h3><span class="st-gap"></span>${actions}<button class="st-x" data-do="close-sheet" aria-label="Close">${ICON.x}</button></div>
    <div class="st-sb">${body}</div></div></div>`;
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
    draft.proposal = proposal;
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

function arrange(style) {
  const draft = S.draft;
  Object.assign(draft, { team: style, roleSelections: {}, models: undefined, agent: undefined, plan: undefined, review: undefined, lead: undefined, workers: undefined, layers: undefined, flow: null, proposal: null });
  S.selected = "";
  stage.moved = false;
  propose();
}

function openDraft(from) {
  if (from || !S.draft) {
    S.draft = blankDraft(from);
    $("input").value = "";
    S.intentCard = null;
  }
  history.replaceState(null, "", location.pathname);
  S.room = { kind: "draft" };
  S.selected = "";
  S.run = null;
  S.folded = new Set();
  stage.moved = false;
  clearStage();
  propose();
  draw();
  $("input").focus();
}

function clearStage() {
  for (const [, entry] of stage.elements) entry.el.remove();
  stage.elements.clear();
}

async function start() {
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
  if (!proposal?.ready || draft.checking || draft.error || S.busy) return;
  const rev = proposal.revision || "";
  const requestBody = {
    ...proposal.request,
    ...(rev ? { revision: rev, launch_key: `${draft.id}:${rev}` } : {}),
    ...(proposal.repo_head ? { repo_head: proposal.repo_head } : {}),
  };
  S.busy = "start";
  draw();
  try {
    const reply = await api("/api/start", requestBody);
    if (draft.repo) keep("repo", draft.repo);
    const deadline = Date.now() + 15000;
    let found = null;
    while (!found && Date.now() < deadline) {
      await refreshRuns();
      found = S.runs.find((run) => run.pid === reply.pid && run.state === "running") || S.runs.find((run) => run.pid === reply.pid);
      if (!found) await new Promise((resolve) => setTimeout(resolve, 350));
    }
    if (draft === S.draft && found) {
      S.draft = null;
      S.intentCard = null;
    }
    if (found && S.room.kind === "draft" && !S.draft) openRun(found.name);
    else if (found) hint("Started. See History for the run.");
    else hint("It started, but has not shown up yet. It will appear at the top of the strip.");
  } catch (error) {
    hint(error.message, true);
  }
  S.busy = "";
  draw();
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
  if (!proposal?.ready || draft.checking || draft.error || S.busy) return;
  const rev = proposal.revision || "";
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
    draft.text = "";
    if (draft.flow?.spec) draft.flow.spec.task = "";
    S.intentCard = null;
    propose();
    showQueue();
  } catch (error) {
    hint(error.message, true);
  }
  S.busy = "";
  draw();
}

function openRun(name) {
  S.room = { kind: "run", name };
  S.run = createRun(name);
  S.offset = 0;
  S.said = [];
  S.intentCard = null;
  S.stopAsked = false;
  $("input").value = "";
  S.selected = "";
  S.folded = new Set();
  stage.moved = false;
  clearStage();
  history.replaceState(null, "", `#${name}`);
  draw();
  pollEvents(true);
}

let polling = false;
async function pollEvents(first = false) {
  if (S.room.kind !== "run" || polling) return;
  const name = S.room.name;
  polling = true;
  try {
    let more = true;
    while (more) {
      const data = await api(`/api/events?run=${encodeURIComponent(name)}&offset=${S.offset}`);
      if (S.room.kind !== "run" || S.room.name !== name) return;
      feedAll(S.run, data.events);
      S.offset = data.offset;
      S.stopAsked = data.stop_requested;
      more = data.more;
      if (data.events.length || first) draw();
    }
    if (hears(S.run.mode)) await loadSaid(name);
    const summary = summaryOf(name);
    if (S.run.end && hears(S.run.mode) && S.run.end.branch && !S.changes.has(name)) loadChange(name);
    if (S.run.end && summary && summary.state === "running") refreshRuns();
  } catch (error) {
    if (first) hint(error.message, true);
  } finally {
    polling = false;
  }
}

// A team that finished with nothing checking its answer is not shown as plainly finished.
// (One model asked a question is: nobody takes that for verified.)
function shownState(state, summary, mode) {
  return state === "done" && summary && summary.outcome === "unverified" && mode !== "ask" ? "unverified" : state;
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

async function loadChange(name, branch = "") {
  const key = branch ? `${name} ${branch}` : name;
  try {
    const data = await api(`/api/diff?run=${encodeURIComponent(name)}${branch ? `&branch=${encodeURIComponent(branch)}` : ""}`);
    S.changes.set(key, data);
  } catch (error) {
    S.changes.set(key, { error: error.message });
  }
  draw();
  return S.changes.get(key);
}

async function refreshRuns() {
  try {
    const [data, queue] = await Promise.all([api("/api/runs"), api("/api/queue")]);
    S.runs = data.runs || [];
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

function editFlow(spec, mode, saved = "", { builtin = false, history = [] } = {}) {
  const draft = S.draft;
  draft.text = spec.task || $("input").value.trim() || draft.text;
  $("input").value = "";
  draft.repo = spec.repo || draft.repo || "";
  if (spec.repo) draft.repoExplicit = true;
  draft.flow = { spec, mode, saved, builtin, history, requireCheck: projectModes.includes(mode) };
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
  if (!spec.nodes.length) {
    proposing++;
    draft.proposal = null;
    draft.checking = false;
    draft.error = "Add a step to the workflow.";
    draw();
    return Promise.resolve(null);
  }
  return propose();
}

let sheetDiscovery = null;
let sheetTicket = 0;

function chooseMode(name) {
  const draft = S.draft;
  if (name === "direct") return arrange("solo");
  if (name === "custom") return editFlow({ name: "Custom", repo: draft.repo, nodes: [], edges: [], limits: {} }, name);
  if (!projectModes.includes(name)) return prepareFlow(name);
  const title = MODES.find((item) => item.toLowerCase() === name);
  const projects = S.projects.filter((project) => project.exists !== false);
  const rows = projects.map((project) => `<option value="${esc(project.path)}">${esc(project.name)}</option>`).join("");
  const lines = draft.flow ? draft.flow.spec.nodes.filter((step) => step.kind === "check" && step.command).map((step) => step.id + "=" + step.command) : draft.proposal?.checks?.lines || [];
  const browseBtn = hasNativePicker() ? '<button class="st-btn" type="button" data-do="browse-sheet-repo">Browse…</button>' : "";
  sheet(title, "Choose the project and its acceptance tests", `
    <label class="st-wfield">Git project<div class="st-wrow"><input class="st-field" name="repo" list="projects" value="${esc(draft.repo)}" placeholder="~/Projects/name" spellcheck="false">${browseBtn}</div></label>
    <datalist id="projects">${rows}</datalist>
    <label class="st-wfield">Checks · one name=command per line<textarea class="st-field is-code" name="checks" rows="4" spellcheck="false" placeholder="Discovered automatically, or enter tests=python3 -m unittest">${esc(lines.join("\n"))}</textarea></label>
    <p class="st-icap">Each command must exit 0. Work starts from the last commit. Inspect the steps and change any model before starting.${name === "continuous" ? " Continuous uses bounded retries and overnight supervision. Keep this Mac awake and powered on." : ""}</p>
    <p class="st-bad" role="alert"></p><div class="st-prow"><button class="st-btn is-main" data-do="prepare" data-name="${name}">Show workflow</button></div>`, { narrow: true });
  const repo = $("sheet").querySelector("[name=repo]");
  const checks = $("sheet").querySelector("[name=checks]");
  const alertEl = $("sheet").querySelector("[role=alert]");
  let manualChecks = Boolean(lines.length);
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
  repo.addEventListener("input", () => {
    manualChecks = false;
    clearTimeout(debounce);
    debounce = setTimeout(() => discoverFor(repo.value.trim()), 180);
  });
  repo.addEventListener("change", () => {
    clearTimeout(debounce);
    discoverFor(repo.value.trim());
  });
  if (draft.repo && !lines.length) discoverFor(draft.repo);
}

async function prepareFlow(name, panel = null) {
  const draft = S.draft;
  const entry = S.workflows.find((item) => item.name === name);
  const repo = panel ? panel.querySelector("[name=repo]").value.trim() : entry?.needs_repo ? draft.repo : "";
  const body = { name, repo, text: $("input").value.trim() || draft.text };
  if (entry?.builtin && entry.needs_repo) {
    Object.assign(body, { models: draft.models, available_models: readyModels() }, draft.roleSelections);
  }
  const showError = (message) => {
    if (panel) panel.querySelector("[role=alert]").textContent = message;
    else hint(message, true);
  };
  if (panel) {
    if (!repo) return showError("Choose or enter a Git project.");
    if (sheetDiscovery) await sheetDiscovery;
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
    if (panel) closeSheet();
    // Only a project chosen here may be carried into this room.
    if (!repo) delete spec.repo;
    const isBuiltin = Boolean(!entry || entry.builtin);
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
  for (const key of Object.keys(LIMITS)) {
    const field = el.querySelector(`[name=${key}]`);
    if (field) values[key] = field.value;
  }
  return {
    values,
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
  for (const key of Object.keys(LIMITS)) {
    const raw = String(pending.values?.[key] ?? "").trim();
    if (!raw) continue;
    const field = popEl?.querySelector(`[name=${key}]`);
    if (field && !field.reportValidity()) return { ok: false, error: `Invalid ${LIMITS[key][0].toLowerCase()}.` };
  }
  const result = commitPendingLimits(draft.flow, pending, hasBuild, S.selected);
  if (!result.ok) return result;
  draft.pendingLimits = null;
  return result;
}

function limitsPopover(anchor, resume = false) {
  const run = S.room.name;
  const spec = resume ? S.run.meta.spec : S.draft.flow.spec;
  const baseLimits = resume ? spec.limits : S.draft.proposal?.request.spec.limits || spec.limits;
  const pending = !resume ? S.draft.pendingLimits : null;
  const shownLimits = pending
    ? Object.fromEntries(Object.keys(LIMITS).map((k) => [k, pending.values[k] ?? ""]))
    : baseLimits;
  const shownContext = pending ? pending.context : spec.context;
  const shownProtect = pending && pending.protect !== null ? pending.protect : (spec.protect || []).join("\n");
  const shownOvernight = pending ? pending.overnight : Boolean(spec.overnight);
  const hasBuild = !resume && spec.nodes.some((step) => step.kind === "build");
  const protect = hasBuild
    ? `<label class="st-wfield">Protect tracked files · one pattern per line<textarea class="st-field" name="protect" rows="2" spellcheck="false" placeholder="tests/*">${esc(shownProtect)}</textarea></label><p class="st-icap">Restore changes to these files before testing the build.</p>` : "";
  const extra = resume ? "<p>Leave blanks to keep the current limits. Supply new totals to extend a budget.</p>" :
    `${protect}<label class="st-wtick"><input type="checkbox" name="overnight"${shownOvernight ? " checked" : ""}> Overnight supervision</label><p>Keep the Mac awake. Sleep interrupts work and shutdown ends the process.</p>`;
  const discardBtn = !resume ? `<button class="st-btn" data-do="discard"${pending?.dirty ? "" : " hidden"}>Discard</button>` : "";
  const el = popover(anchor, `<b>${resume ? "Resume from checkpoint" : "Run limits"}</b>${limitsHTML(shownLimits, resume, shownContext)}${extra}
    <p class="st-bad" data-el="limerr" role="alert"></p>
    <div class="st-prow"><button class="st-btn is-main" data-do="apply">${resume ? "Resume" : "Apply"}</button>${discardBtn}</div>`, {
    apply: () => {
      if (resume) {
        const next = {};
        for (const field of el.querySelectorAll("input[type=number]")) {
          if (!field.reportValidity()) return "stay";
          if (field.value) next[field.name] = field.name === "usd" ? field.value.trim() : field.valueAsNumber;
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
    const syncPending = () => {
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

async function stopRun() {
  if (S.room.kind !== "run") return;
  try {
    await api(`/api/stop?run=${encodeURIComponent(S.room.name)}`, null);
    S.stopAsked = true;
    hint("Stopping. What has been committed so far stays on its branch.");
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

async function keepResult(name = S.room.name, revision = S.changes.get(name)?.revision) {
  if (S.room.kind !== "run" || name !== S.room.name || !revision || revision !== S.run.end?.revision) {
    hint("Open the verified change again before keeping it.", true);
    return;
  }
  try {
    await api(`/api/accept?run=${encodeURIComponent(name)}`, { revision });
    hint("Kept. Your project now has this change. Nothing was pushed.");
    await loadChange(name);
    refreshLists();
  } catch (error) {
    hint(error.message, true);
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
    const current = change?.revision && change.revision === S.run.end?.revision;
    context = { draft: false, live, takes, folded: S.folded, density: S.density, kept: Boolean(current && change.kept), canAccept: Boolean(current && change.accept), run: room.name, revision: change?.revision, stat: change ? statLine(change.stat) : "" };
  }
  S.graph = graph;
  // What frames the stage is settled first, so the picture is fitted to the room it really has.
  const node = findNode(graph, S.selected);
  const inspecting = Boolean(node) && ["seat", "group", "tests", "step"].includes(node.kind);
  const framed = (strip) => `${strip}|${inspecting}`;
  // The sidebar shows when it has something to show (running or pinned work, or a visit to
  // an earlier run), unless the person has said otherwise.
  const busy = S.runs.some((run) => (run.state === "running" && !run.archived) || run.pinned);
  S.strip = S.stripWish ? S.stripWish === "on" : busy;
  root.classList.toggle("no-strip", !S.strip);
  root.classList.toggle("has-ins", inspecting);
  const reframed = framed(S.strip) !== S.frame;
  S.frame = framed(S.strip);
  paintDock(graph);
  stage.setGraph(graph, { ...context, refit: reframed, keepView: Boolean(options.keepView) });
  stage.select(S.selected);
  if (inspecting && !options.keepView) stage.reveal(S.selected);
  paintWelcome(graph);
  paintBar(graph);
  paintStrip();
  paintHistory();
  if (inspecting) paintInspector(graph, node);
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
  $("lead").innerHTML = S.strip ? "" : `<button class="st-ib${S.hist.open ? " is-on" : ""}" data-do="history" title="History" aria-label="History">${ICON.clock}</button><button class="st-ib" data-do="new" title="New room" aria-label="New room">${ICON.plus}</button>`;
  const qInfo = summarizeQueue(S.queue);
  const queuePill = qInfo.active > 0 || qInfo.held
    ? `<button class="st-btn${qInfo.held ? " is-warn" : ""}" data-do="open-queue" title="${esc(qInfo.status)}">Queue · ${qInfo.held ? "held" : qInfo.active}</button>`
    : "";
  if (S.room.kind === "draft") {
    const draft = S.draft;
    const project = projectOf(draft.repo);
    const proposal = draft.proposal;
    t1.textContent = draft.flow ? draft.flow.saved || draft.flow.spec.name : "New room";
    t2.innerHTML = `<button data-do="project">${ICON.folder}${esc(draft.repo ? (project ? project.name : draft.repo.split("/").pop()) : "No project: just answer")}${ICON.chevron}</button>`;
    read.innerHTML = proposal ? `up to <b>${proposal.calls}</b> ${draft.flow ? "" : "model "}${proposal.calls === 1 ? "call" : "calls"}` : "";
    const pendingLim = Boolean(draft.pendingLimits?.dirty);
    const hasUnsubmitted = Boolean($("input").value.trim());
    const ready = proposal && proposal.ready && draft.text.trim() && !pendingLim && !hasUnsubmitted;
    const canUndo = Boolean(draft.flow?.history?.length);
    const edit = draft.flow ? `<button class="st-btn" data-do="add-step">${ICON.plus} Add step</button>
      ${canUndo ? '<button class="st-btn" data-do="undo-flow" title="Undo last graph edit">Undo</button>' : ""}
      <button class="st-btn${pendingLim ? " is-warn" : ""}" data-do="limits">${draft.flow.spec.overnight ? "Overnight · " : ""}Limits${pendingLim ? " • pending" : ""}</button>
      <button class="st-btn" data-do="validate">Validate</button>
      <button class="st-btn" data-do="save-flow"${!proposal || draft.checking || pendingLim ? " disabled" : ""}>Save</button>` : "";
    const queueBtn = `<button class="st-btn" data-do="enqueue" title="Run after queued work"${ready && !S.busy ? "" : " disabled"}>${S.busy === "queue" ? "Queueing…" : "Add to queue"}</button>`;
    actions.innerHTML = `${queuePill}${edit}<button class="st-btn" data-do="load-flow">Open</button><button class="st-ib" data-do="more" title="More" aria-label="More">${ICON.more}</button>${queueBtn}<button class="st-btn is-main is-big st-main" data-do="start"${ready && !S.busy ? "" : " disabled"}>${S.busy === "start" ? "Starting…" : "Start"}</button>`;
    return;
  }
  const summary = summaryOf(S.room.name);
  const live = isLive();
  const totals = graph.totals || {};
  const whole = (summary && titleOf(summary)) || graph.task.split("\n")[0] || "Opening…";
  const shown = summary && summary.label ? summary.label : shortTitle(whole);
  t1.innerHTML = summary ? `<button data-do="rename-open" title="${esc(whole)} (click to rename)">${esc(shown)}</button>` : esc(shown);
  const words = { running: totals.working ? `${plural(totals.working, "agent")} working` : "working", done: "finished", unverified: "finished, not verified", failed: "did not pass", stopped: "stopped", interrupted: "cut short" };
  const where = summary && summary.project ? `${summary.project.name} · ` : "";
  // The engine's own word for how it ended (out of budget, say), and why, when it has one.
  const ending = graph.outcome === "out of budget" ? "out of budget" : words[shownState(graph.state, summary, graph.mode)] || "";
  const reason = graph.reason && ["stopped", "failed", "unverified"].includes(graph.state) ? ` · ${graph.reason}` : "";
  t2.textContent = `${where}${S.stopAsked && live ? "stopping…" : ending + reason}`;
  const parts = [];
  if (totals.calls) parts.push(`<b>${totals.calls}</b> ${totals.calls === 1 ? "call" : "calls"}`);
  if (summary && summary.seconds !== null && summary.seconds !== undefined) parts.push(seconds(summary.seconds));
  if (totals.calls && totals.priced) parts.push(money(totals.cost, totals.estimated));
  read.innerHTML = parts.join(" · ");
  let main = "";
  if (live) main = `<button class="st-btn is-stop st-main" data-do="stop"${S.stopAsked ? " disabled" : ""}>${ICON.stop} Stop</button>`;
  else if (summary?.resumable && graph.mode === "flow" && S.run.meta?.spec) main = `<button class="st-btn is-main st-main" data-do="resume"${S.busy ? " disabled" : ""}>${S.busy === "resume" ? "Resuming…" : "Resume"}</button>`;
  else main = '<button class="st-btn st-main" data-do="again">Ask again</button>';
  if (graph.mode === "flow" && S.run.end?.facts?.length) main = '<button class="st-btn" data-do="summary">Summary</button>' + main;
  actions.innerHTML = `${queuePill}<button class="st-ib" data-do="more" title="More" aria-label="More">${ICON.more}</button>${main}`;
}

function titleOf(run) {
  return run.label || run.title || run.mode;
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

// The strip holds what is being worked on: what is running, what was pinned, and the room
// that is open. Everything else that ever ran is in History.
function paintStrip() {
  const open = S.room.kind === "run" ? S.room.name : "";
  const pile = (run) => {
    const dot = run.state === "running" ? '<i class="st-live"></i>' : "";
    return `<button class="st-pile${run.name === open ? " is-on" : ""}" data-do="open-run" data-name="${esc(run.name)}" title="${esc(titleOf(run))}">${dot}<span class="st-cluster">${faces(run)}</span><span class="st-pt">${esc(titleOf(run))}</span><span class="st-pw">${esc(run.state === "running" ? "now" : when(run.started))}</span></button>`;
  };
  const piles = [];
  if (S.draft) {
    piles.push(`<button class="st-pile is-new${S.room.kind === "draft" ? " is-on" : ""}" data-do="open-draft"><span class="st-cluster">${ICON.plus}</span><span class="st-pt">New room</span></button>`);
  }
  const working = S.runs.filter((run) => run.state === "running" && !run.archived);
  const pinned = S.runs.filter((run) => run.pinned && run.state !== "running").sort((a, b) => (a.group || "").localeCompare(b.group || ""));
  const shown = new Set([...working, ...pinned].map((run) => run.name));
  const visiting = open && !shown.has(open) ? summaryOf(open) : null;
  if (visiting) piles.push(pile(visiting));
  for (const run of working) piles.push(pile(run));
  let group = "";
  for (const run of pinned) {
    if ((run.group || "") !== group) {
      group = run.group || "";
      if (group) piles.push(`<div class="st-glabel" title="${esc(group)}">${esc(group)}</div>`);
    }
    piles.push(pile(run));
  }
  const html = piles.join("");
  const el = $("piles");
  if (el.dataset.html !== html) {
    el.innerHTML = html;
    el.dataset.html = html;
  }
  $("histbtn").classList.toggle("is-on", S.hist.open);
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
  const words = (run) => [titleOf(run), run.title, run.group, run.project ? run.project.name : "", ...(run.models || []).map((model) => person(model).name)].join(" ").toLowerCase();
  const found = pool.filter((run) => !query || query.split(/\s+/).every((word) => words(run).includes(word)));
  const sections = new Map();
  for (const run of found) if (run.group) sections.set(run.group, [...(sections.get(run.group) || []), run]);
  const named = [...sections.keys()].sort((a, b) => a.localeCompare(b));
  for (const name of ["Today", "Yesterday", "This week", "Earlier"]) {
    const rows = found.filter((run) => !run.group && bucket(run) === name);
    if (rows.length) sections.set(` ${name}`, rows); // a leading space keeps these apart from groups
  }
  const state = { running: "working now", done: "finished", unverified: "finished, not verified", failed: "did not pass", stopped: "stopped", interrupted: "cut short" };
  const open = S.room.kind === "run" ? S.room.name : "";
  const out = [];
  for (const key of [...named, ...[...sections.keys()].filter((name) => name.startsWith(" "))]) {
    const rows = sections.get(key);
    const folded = S.hist.folded.has(key) && !query;
    out.push(`<button class="st-hsec${folded ? " is-folded" : ""}" data-do="hist-fold" data-key="${esc(key)}">${ICON.chevron}${esc(key.trim())}<em>${rows.length}</em></button>`);
    if (folded) continue;
    for (const run of rows) {
      const where = run.project ? `${run.project.name} · ` : "";
      out.push(`<button class="st-hrow${run.name === open ? " is-on" : ""}" data-do="open-run" data-name="${esc(run.name)}" title="${esc(titleOf(run))}"><span class="st-cluster">${faces(run, 2, 18)}</span><span><b>${esc(titleOf(run))}</b><small>${esc(where)}${esc(when(run.started))} · <i>${esc(run.outcome === "out of budget" ? "out of budget" : state[shownState(run.state, run, run.mode)] || run.state)}</i></small></span><span class="st-hact${run.pinned ? " is-pinned" : ""}"><span class="${run.pinned ? "is-on" : ""}" data-do="pin" data-name="${esc(run.name)}" title="${run.pinned ? "Unpin" : "Pin to the sidebar"}">${run.pinned ? ICON.pinned : ICON.pin}</span><span data-do="session-menu" data-name="${esc(run.name)}" title="More">${ICON.more}</span></span></button>`);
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
  $("to").innerHTML = ICON.everyone;
  $("send").innerHTML = ICON.up;
  let line = "";
  let warm = false;
  if (mode === "draft") {
    input.disabled = false;
    const seats = graph.seats || [];
    const one = seats.length === 1 ? seats[0].who : null;
    const project = projectOf(draft.repo);
    const where = project ? ` in ${project.name}` : "";
    if (one) $("to").innerHTML = avatar(one, 24);
    if (draft.text) input.placeholder = "Refine the request, modify the workflow, or press Start above";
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
    input.placeholder = talking ? `Ask about this result, or continue with ${graph.seats.length === 1 ? graph.seats[0].who.short : "the models"}` : "Ask about this result (why a check failed, what changed), or use /new for a new task";
    if (talking && graph.seats.length === 1) $("to").innerHTML = avatar(graph.seats[0].who, 24);
  }
  paintIntentCard();
  sug.hidden = !line;
  sug.classList.toggle("is-warm", warm);
  sug.innerHTML = line ? `${warm ? ICON.warn : ""}<span>${esc(line)}</span>` : "";
  $("send").classList.toggle("is-ready", Boolean(input.value.trim()));
}

function paintIntentCard() {
  const box = $("icard");
  if (!box) return;
  const card = S.intentCard;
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
    const links = (card.links || []).map((l, idx) => `<button class="st-btn${idx === 0 ? " is-main" : ""}" type="button" data-do="evidence-link" data-index="${idx}">${esc(l.label)}</button>`).join("");
    const askModel = S.room.kind === "run" && S.run?.mode === "ask" && !isLive()
      ? `<button class="st-btn" type="button" data-do="continue-ask" data-text="${esc(card.question)}">Send follow-up to model</button>` : "";
    html = `<div class="st-icard-h">${ICON.doc}<span>Evidence · ${esc(card.question)}</span>${dismiss}</div>
      <div class="st-icard-b">${esc(card.answer)}</div>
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
    html = `<div class="st-icard-h">${ICON.branch}<span>Graph modified · objective ${d.objective_preserved ? "preserved" : "updated"}</span>${dismiss}</div>
      ${changes.length ? `<div class="st-icard-b">${esc(changes.join("  ·  "))}</div>` : ""}
      ${checks ? `<ul class="st-icard-list">${checks}</ul>` : ""}
      <div class="st-prow"><button class="st-btn" type="button" data-do="undo-flow">Undo graph change</button></div>`;
  } else if (card?.kind === "clarify" || card?.kind === "engineering") {
    tone = "is-warm";
    const prereqs = (card.prerequisites || []).map((p) => `<li>${esc(p)}</li>`).join("");
    const projBtns = (card.projects || []).map((p) => `<button class="st-btn" type="button" data-do="pick-intent-repo" data-path="${esc(p.path)}">${ICON.folder}${esc(p.name)}</button>`).join("");
    const browse = card.kind === "engineering" && hasNativePicker() ? '<button class="st-btn" type="button" data-do="browse-intent-repo">Browse…</button>' : "";
    const choices = (card.choices || []).map((c, idx) => `<button class="st-btn${idx === 0 ? " is-main" : ""}" type="button" data-do="clarify-choice" data-index="${idx}">${esc(c.label)}</button>`).join("");
    html = `<div class="st-icard-h">${ICON.warn}<span>${esc(card.question || "Missing prerequisites")}</span>${dismiss}</div>
      ${prereqs ? `<ul class="st-icard-list">${prereqs}</ul>` : ""}
      ${projBtns || browse || choices ? `<div class="st-prow">${projBtns}${browse}${choices}</div>` : ""}`;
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

function diffHTML(patch) {
  const files = String(patch || "").split(/^diff --git /m).filter((part) => part.trim());
  if (!files.length) return '<div class="st-empty">This branch has no changes yet.</div>';
  const out = [];
  for (const file of files) {
    const lines = file.split("\n");
    const plus = lines.find((line) => line.startsWith("+++ "));
    const minus = lines.find((line) => line.startsWith("--- "));
    let name = plus && plus !== "+++ /dev/null" ? plus.slice(6) : minus ? minus.slice(6) : lines[0].split(" ")[0].replace(/^a\//, "");
    if (plus === "+++ /dev/null") name += " (removed)";
    out.push(`<div class="st-fname">${esc(name)}</div><div class="st-code">`);
    let oldLine = 0;
    let newLine = 0;
    let shown = 0;
    let inside = false;
    for (const line of lines) {
      const hunk = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)/);
      if (hunk) {
        if (inside) out.push('<div class="st-hunk"></div>');
        oldLine = Number(hunk[1]);
        newLine = Number(hunk[2]);
        inside = true;
        continue;
      }
      if (!inside || line.startsWith("\\")) continue;
      shown += 1;
      if (shown > 600) continue;
      const sign = line[0];
      const text = esc(line.slice(1)) || " ";
      if (sign === "+") {
        out.push(`<div class="st-dl is-add"><span class="st-ln">${newLine}</span><span class="st-sg">+</span><span class="st-tx">${text}</span></div>`);
        newLine += 1;
      } else if (sign === "-") {
        out.push(`<div class="st-dl is-del"><span class="st-ln">${oldLine}</span><span class="st-sg">−</span><span class="st-tx">${text}</span></div>`);
        oldLine += 1;
      } else {
        out.push(`<div class="st-dl"><span class="st-ln">${newLine}</span><span class="st-sg"></span><span class="st-tx">${text}</span></div>`);
        oldLine += 1;
        newLine += 1;
      }
    }
    if (shown > 600) out.push(`<div class="st-dl"><span class="st-ln"></span><span class="st-sg"></span><span class="st-tx st-dim">… ${shown - 600} more lines</span></div>`);
    out.push("</div>");
  }
  return out.join("");
}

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
  if (!loading || $("sheet").firstChild !== loading || S.room.kind !== "run" || S.room.name !== name) return;
  if (data.error) {
    sheet(title, "", `<div class="st-empty">${esc(data.error)}</div>`, { narrow: true });
    return;
  }
  const chosen = group ? group.chosen : true;
  const current = chosen && S.run.end?.ok && data.revision && data.revision === S.run.end.revision;
  const keepButton = current && (data.kept || data.accept) ? (data.kept ? `<span class="st-btn is-done">${ICON.check} Kept</span>` : `<button class="st-btn is-main" data-do="keep" data-run="${esc(name)}" data-revision="${esc(data.revision)}">Keep</button>`) : "";
  sheet(title, `${statLine(data.stat) || "no changes"}${data.truncated ? " · only the first part is shown" : ""}`, diffHTML(data.diff) + terminalDiffHTML(data), { actions: keepButton });
}

function showQueue(reset = true) {
  S.activeSheet = "queue";
  const info = summarizeQueue(S.queue);
  if (!reset && $("sheet").firstChild) {
    const bodyEl = $("sheet").querySelector(".st-sb");
    if (bodyEl) bodyEl.innerHTML = queueSheetHTML(S.queue);
    return;
  }
  sheet("Queue", info.status, queueSheetHTML(S.queue));
}

async function runQueueAction(body) {
  try {
    S.queue = await api("/api/queue", body);
    showQueue(false);
    draw();
  } catch (error) {
    hint(error.message, true);
  }
}

function showUsage(days = S.usageDays, reset = true) {
  S.usageDays = Number(days) || 0;
  keep("usageDays", String(S.usageDays));
  S.activeSheet = "usage";
  const bodyHTML = usageSheetHTML(S.runs, S.usageDays);
  if (!reset && $("sheet").firstChild) {
    const bodyEl = $("sheet").querySelector(".st-sb");
    if (bodyEl) bodyEl.innerHTML = bodyHTML;
    return;
  }
  sheet("Usage", "local runs and API list-price equivalents", bodyHTML);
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
  ["Interrupting an agent in the middle of a round", "What you tell a builder or workflow is received before the next agent step, not mid-call. Stopping a take or run is immediate."],
  ["Speaking to a standalone swarm or side-by-side answers", "Direct ask and standalone swarm calls have no multi-step inbox. Builds and workflows receive notes and show who answered."],
  ["Resuming a Direct run", "Only workflows keep checkpoints. Resume reuses completed calls and checks. An unfinished command may run again. Older checkpoints without integrity evidence cannot resume."],
  ["Changing the graph structure after Start", "During a run you can send notes, stop a take and adjust editable step settings. Add or connect steps before starting."],
  ["Sleep and reboot survival for unattended runs", "Queued and overnight runs continue when the window closes and keep an idle-sleep assertion while active, but forced sleep suspends work and reboot requires Resume."],
  ["Carrying a coding session directly into a new task", "Replying to a finished question continues that session. Explaining a finished build uses local evidence; new coding work starts a fresh isolated branch."],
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
  sheet("What does not work yet", "everything else on this screen is real", `<div class="st-prose" style="white-space:normal">${rows}</div>`, { narrow: true });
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

function checksPopover(anchor) {
  const draft = S.draft;
  const lines = (draft.proposal.checks && draft.proposal.checks.lines) || [];
  const el = popover(
    anchor,
    `<b>What must pass</b><p>One command for each line, written as name=command. It is run for the agents after every round; they cannot mark their own work as done.</p><textarea class="st-field is-code" rows="3" spellcheck="false" style="margin-top:8px">${esc(lines.join("\n"))}</textarea><div class="st-prow"><button class="st-btn is-main" data-do="save">Use these</button><button class="st-btn" data-do="try">Try them now</button></div><p class="st-icap" data-el="tried"></p>`,
    {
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
}

function projectPopover(anchor) {
  const draft = S.draft;
  const rows = S.projects
    .filter((project) => project.exists !== false)
    .map((project) => {
      const rem = project.path !== draft.repo ? `<span class="st-x" data-do="remove-proj" data-path="${esc(project.path)}" role="button" title="Remove from list" aria-label="Remove ${esc(project.name)}">${ICON.x}</span>` : "";
      return `<div class="st-wrow" style="margin-bottom:2px"><button class="st-opt${project.path === draft.repo ? " is-on" : ""}" style="flex:1" data-do="choose" data-path="${esc(project.path)}">${ICON.folder}<span><b>${esc(project.name)}</b><small>${esc(project.path.replace(/^\/Users\/[^/]+/, "~"))}</small></span></button>${rem}</div>`;
    })
    .join("");
  const browseBtn = hasNativePicker() ? '<button class="st-btn" type="button" data-do="browse">Browse…</button>' : "";
  const el = popover(
    anchor,
    `<h4>Work in</h4>${rows}<button class="st-opt${draft.repo ? "" : " is-on"}" data-do="choose" data-path="">${ICON.everyone}<span><b>No project</b><small>just answer; nothing is changed</small></span></button><h4>Another folder</h4><input type="text" placeholder="~/Projects/name" spellcheck="false"><div class="st-prow"><button class="st-btn" data-do="add">Use this folder</button>${browseBtn}</div>`,
    {
      choose: (data) => setProject(data.path, true),
      "remove-proj": (data) => {
        api("/api/projects", { action: "remove", path: data.path })
          .then((res) => {
            S.projects = res.projects;
            closePop();
            projectPopover(anchor);
          })
          .catch((err) => hint(err.message, true));
        return "stay";
      },
      browse: () => {
        pickNativeFolder().then((folder) => {
          if (!folder) return;
          el.querySelector("input").value = folder;
          el.querySelector("[data-do=add]").click();
        });
        return "stay";
      },
      add: () => {
        const path = el.querySelector("input").value.trim();
        if (!path) return "stay";
        api("/api/projects", { action: "add", path })
          .then((data) => {
            S.projects = data.projects;
            const added = data.projects.find((project) => project.path.endsWith(path.replace(/^~/, "").replace(/\/$/, "")));
            setProject(added ? added.path : path, true);
            closePop();
          })
          .catch((error) => hint(error.message, true));
        return "stay";
      },
    },
    true,
  );
}

function setProject(path, explicitChoice = true) {
  const draft = S.draft;
  Object.assign(draft, { repo: path, repoExplicit: Boolean(path && explicitChoice), roleSelections: {}, models: undefined, agent: undefined, plan: undefined, review: undefined, lead: undefined, workers: undefined, layers: undefined, checks: undefined, untested: false });
  keep("repo", path);
  stage.moved = false;
  if (draft.flow) {
    if (path && draft.flow.mode === "engineering" && draft.flow.spec.nodes.some((n) => n.kind === "check" && !n.command)) {
      api("/api/propose", { repo: path, team: "solo" }).then((p) => {
        if (draft !== S.draft || !draft.flow) return;
        const firstLine = (p.checks?.lines || [])[0] || "";
        const cmd = firstLine.includes("=") ? firstLine.slice(firstLine.indexOf("=") + 1).trim() : "";
        if (cmd) {
          for (const n of draft.flow.spec.nodes) if (n.kind === "check" && !n.command) n.command = cmd;
        }
        if (S.intentCard?.kind === "engineering") S.intentCard = null;
        checkDraft();
      }).catch(() => checkDraft());
      return;
    }
    if (draft.flow.spec.nodes.some((node) => node.command)) hint("Project changed. Review each test command before starting.");
    checkDraft();
  } else propose();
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
    if (link.open === "summary" && S.run?.end?.facts?.length) showSummary();
    else if (link.open === "change") showChange("");
    else if (link.open === "answer") showAnswer({});
    else if (link.open === "tests") {
      const testNode = flatNodes((S.graph?.columns || []).flat()).find((n) => n.kind === "tests");
      if (testNode) {
        S.selected = testNode.id;
        draw();
      }
    } else if (link.open === "step-evidence") {
      const targetSeat = flatNodes((S.graph?.columns || []).flat()).find((n) => n.kind === "seat" && (n.step === link.target || n.id.endsWith("." + link.target)));
      if (targetSeat) {
        S.selected = targetSeat.id;
        draw();
      }
    }
  };
  if (link.run && (S.room.kind !== "run" || S.room.name !== link.run)) {
    const keepCard = S.intentCard;
    openRun(link.run);
    S.intentCard = keepCard;
    setTimeout(go, 350);
  } else go();
}

async function submit() {
  const input = $("input");
  const text = input.value.trim();
  const mode = sayMode();
  if (text.startsWith("/")) {
    input.value = "";
    paintSlash();
    runCommand(text);
    draw();
    return;
  }
  if (!text) {
    // Empty Return never silently launches a draft. Start is always explicit.
    draw();
    return;
  }
  if (mode === "live") {
    const target = sayTarget(S.graph);
    if (!target) return;
    input.value = "";
    tell(target.to, "note", text).then((sent) => {
      if (sent) hint(target.who ? `Sent. ${target.who.short} receives it before its next round.` : "Sent. Delivered before the next step.");
      else input.value = text;
    });
    draw();
    return;
  }

  const ticket = ++intentTicket;
  const currentRoom = { ...S.room };
  const draftSnap = S.draft;
  input.value = "";
  draw();
  try {
    const decision = await api("/api/intent", {
      text,
      room: currentRoom,
      selected_run: currentRoom.kind === "run" ? currentRoom.name : "",
      models: draftSnap?.models?.length ? draftSnap.models : readyModels(),
      draft: draftSnap ? {
        text: draftSnap.text,
        repo: draftSnap.repo,
        repo_explicit: Boolean(draftSnap.repoExplicit),
        checks: draftSnap.checks,
        ...draftSnap.roleSelections,
        effort: draftSnap.effort,
        efforts: draftSnap.efforts,
        flow: draftSnap.flow ? {
          spec: draftSnap.flow.spec,
          mode: draftSnap.flow.mode,
          saved: draftSnap.flow.saved,
        } : null,
        proposal: draftSnap.proposal,
      } : {},
    });
    if (ticket !== intentTicket) return;

    if (decision.intent === "conversation" || decision.intent === "clarify") {
      S.intentCard = { kind: decision.intent, ...decision, pendingText: text };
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
      S.draft = blankDraft({ text: "", repo: "" });
      S.room = { kind: "draft" };
      S.run = null;
      history.replaceState(null, "", location.pathname);
    }
    const draft = S.draft;

    if (decision.intent === "create") {
      const prevHistory = draft.flow?.history || [];
      if (draft.flow?.spec?.nodes?.length) pushHistory(draft.flow, S.selected);
      draft.text = decision.spec.task || "";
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
      });
      return;
    }
    if (decision.intent === "engineering") {
      draft.text = text;
      draft.repo = decision.repo || "";
      draft.repoExplicit = Boolean(decision.repo);
      S.intentCard = (!decision.repo || decision.prerequisites?.length)
        ? { kind: "engineering", question: decision.question, prerequisites: decision.prerequisites, projects: decision.projects }
        : null;
      editFlow(decision.spec, "engineering", "", { builtin: true });
      return;
    }

    // Standard task or role conflict on an open draft.
    if (decision.detached_repo) {
      draft.repo = "";
      draft.repoExplicit = false;
      hint("Answering without modifying the remembered project. Choose a project at top left if you want a build.");
    }
    S.intentCard = null;
    draft.text = text;
    await (draft.flow ? checkDraft() : propose());
  } catch (error) {
    if (ticket !== intentTicket) return;
    input.value = text;
    hint(error.message, true);
    draw();
  }
}

// Carry a conversation on: the same agents, each with its own session of what was said.
async function reply(text) {
  const name = S.room.name;
  const agents = [...S.run.agents.values()].map((agent) => (agent.model ? `${agent.provider}:${agent.model}` : agent.provider));
  S.busy = "start";
  try {
    const started = await api("/api/start", { mode: "ask", text, agents: agents.join(" "), continue: name, cwd: (S.run.meta && S.run.meta.cwd) || "" });
    const deadline = Date.now() + 15000;
    let found = null;
    while (!found && Date.now() < deadline) {
      await refreshRuns();
      found = S.runs.find((run) => run.pid === started.pid);
      if (!found) await new Promise((resolve) => setTimeout(resolve, 350));
    }
    if (found) openRun(found.name);
  } catch (error) {
    hint(error.message, true);
    $("input").value = text;
  }
  S.busy = "";
  draw();
}

function againFrom(name) {
  const summary = summaryOf(name);
  const task = S.run && S.run.meta ? String(S.run.meta.task || S.run.meta.question || "") : "";
  const spec = S.run?.meta?.spec;
  openDraft({ text: task.trim() || (summary ? summary.title : ""), repo: summary && summary.project ? summary.project.path : "" });
  if (spec?.nodes) editFlow(structuredClone(spec), "custom");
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
    if (name === "instructions" && spec.role_decisions?.[step.id]) spec.role_decisions[step.id] = "edited";
    if (name === "model" && target.effort && !effortsOf(value).some((one) => one.id === target.effort)) delete target.effort;
  }
  checkDraft();
});

S.stripWish = ["on", "off"].includes(keep("strip")) ? keep("strip") : "";
$("sidebtn").innerHTML = ICON.sidebar;
$("histbtn").innerHTML = ICON.clock;
$("zoom").innerHTML = `<button data-do="zoom-out" aria-label="Zoom out">${ICON.minus}</button><span class="st-pc">100%</span><button data-do="zoom-in" aria-label="Zoom in">${ICON.plus}</button><span class="st-sep"></span><button data-do="fit">Fit</button>`;
$("newbtn").innerHTML = ICON.plus;

root.addEventListener("click", (event) => {
  const button = event.target.closest("[data-do]");
  const keepLimitsPop = openPop?.dataset.pop === "limits" && button?.dataset.do === "validate";
  if (openPop && !event.target.closest(".st-pop") && !keepLimitsPop) closePop();
  if (!button || button.closest(".st-pop")) return;
  const action = button.dataset.do;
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
  else if (action === "open-draft") openDraft();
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
  else if (action === "start") {
    if ($("input").value.trim()) {
      submit().then(() => hint("Proposal updated. Review the steps and press Start to launch."));
    } else start();
  } else if (action === "enqueue") {
    if ($("input").value.trim()) {
      submit().then(() => hint("Proposal updated. Review the steps and press Add to queue."));
    } else enqueue();
  } else if (action === "open-queue") showQueue();
  else if (action === "open-usage") showUsage(S.usageDays);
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
  else if (action === "browse-sheet-repo") {
    pickNativeFolder().then((folder) => {
      const repoField = $("sheet")?.querySelector("[name=repo]");
      if (folder && repoField) {
        repoField.value = folder;
        repoField.dispatchEvent(new Event("change", { bubbles: true }));
      }
    });
  }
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
      if (S.room.kind !== "draft" || !S.draft) {
        S.draft = blankDraft({ text: smoke.task, repo: "" });
        S.room = { kind: "draft" };
        S.run = null;
      }
      S.draft.text = smoke.task;
      S.draft.repo = "";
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
  else if (action === "pick-intent-repo") setProject(button.dataset.path, true);
  else if (action === "browse-intent-repo") {
    pickNativeFolder().then((folder) => {
      if (!folder) return;
      api("/api/projects", { action: "add", path: folder })
        .then((data) => {
          S.projects = data.projects;
          const added = data.projects.find((p) => p.path.endsWith(folder.replace(/^~/, "").replace(/\/$/, "")));
          setProject(added ? added.path : folder, true);
        })
        .catch((err) => hint(err.message, true));
    });
  }
  else if (action === "clarify-choice") {
    const choice = S.intentCard?.choices?.[Number(button.dataset.index)];
    const pendingText = S.intentCard?.pendingText || "";
    S.intentCard = null;
    if (!choice) draw();
    else if (choice.act === "inspect-last" && choice.run) openRun(choice.run);
    else if (choice.act === "choose-repo" && choice.path) {
      openDraft({ text: pendingText, repo: choice.path });
    } else if (choice.act === "mode-engineering") chooseMode("engineering");
    else if (choice.act === "mode-swarm") chooseMode("swarm");
    else if (choice.act === "load-flow") workflowPicker($("actions")?.querySelector("[data-do=load-flow]") || button);
  }
  else if (action === "limits") limitsPopover(button);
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
  else if (action === "keep") keepResult(button.dataset.run, button.dataset.revision).then(() => closeSheet());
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
  } else if (action === "stop") {
    popover(button, '<b>Stop everything?</b><p>Agents stop where they are. What they have committed so far stays on its branch.</p><div class="st-prow"><button class="st-btn is-stop" data-do="yes">Stop</button><button class="st-btn" data-do="no">Carry on</button></div>', { yes: () => stopRun(), no: () => null });
  } else if (action === "more") {
    const here = S.room.kind === "run" ? summaryOf(S.room.name) : null;
    const session = here ? `<button data-do="pin">${here.pinned ? "Unpin from the sidebar" : "Pin to the sidebar"}</button><button data-do="group">${here.group ? "Move to another group…" : "Put in a group…"}</button><button data-do="archive">${here.archived ? "Unarchive" : "Archive"}</button>` : "";
    const folder = S.room.kind === "run" ? '<button data-do="folder">Show this run\'s folder</button>' : "";
    const effort = S.room.kind === "draft" && !S.draft.flow ? `<button data-do="effort">Effort for everyone: ${esc(effortName(S.draft.effort) || "each model's own")}…</button>` : "";
    const repo = S.room.kind === "draft" ? S.draft.repo : here?.project?.path || S.run.meta?.repo;
    const projFolder = repo ? '<button data-do="proj-folder">Open project folder</button>' : "";
    const context = repo ? '<button data-do="context">Shared project context…</button>' : "";
    const qInfo = summarizeQueue(S.queue);
    const qBadge = qInfo.active ? ` (${qInfo.active})` : qInfo.held ? " (held)" : "";
    popover(button, `<div class="st-menu">${effort}${session}${folder}${projFolder}${context}<button data-do="queue">Queue${esc(qBadge)}…</button><button data-do="usage">Usage & totals…</button><button data-do="models">Check which models answer…</button><button data-do="notyet">What does not work yet</button></div>`, {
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
$("input").addEventListener("input", () => {
  paintSlash();
  draw();
});
$("input").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
    event.preventDefault();
    submit();
  }
});
function toggleStrip() {
  S.stripWish = S.strip ? "off" : "on";
  keep("strip", S.stripWish);
  draw();
}

document.addEventListener("keydown", (event) => {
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
  if (event.key !== "Escape") return;
  if ($("sheet").firstChild) closeSheet();
  else if (openPop) closePop();
  else if (S.hist.open) {
    S.hist.open = false;
    draw();
  } else if (S.selected) {
    S.selected = "";
    draw();
  }
});
root.addEventListener("contextmenu", (event) => {
  const pile = event.target.closest(".st-pile[data-name], .st-hrow[data-name]");
  if (!pile) return;
  event.preventDefault();
  sessionMenu(pile, pile.dataset.name);
});
// The picture always follows the window.
window.addEventListener("resize", () => stage.fitAll(true));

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

window.addEventListener("hashchange", () => openFromHash());

async function boot() {
  const savedDays = keep("usageDays");
  if (savedDays !== null && savedDays !== "") S.usageDays = Number(savedDays) || 0;
  api("/api/version").then(({ commit, dirty }) => {
    $("version").textContent = commit + (dirty ? " · modified" : "");
  }).catch(() => { $("version").textContent = "Revision unknown"; });
  await Promise.all([refreshRuns(), refreshLists()]);
  openDraft({});
  openFromHash();
  setInterval(async () => {
    await refreshRuns();
    if (S.room.kind === "draft" || !polling) draw();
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
}

boot();
