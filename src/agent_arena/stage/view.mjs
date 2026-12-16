// Draws the stage: every box the layout placed becomes one element, kept by id so that a tile
// stays the same tile while its content changes and it glides when the picture is rearranged.
// Also the surface itself: dragging it, zooming it, fitting everything into the free part of
// the window.

import { fit, layout } from "./layout.mjs";
import { effortName, person, plural } from "./people.mjs";

export function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => `&#${char.charCodeAt(0)};`);
}

const svg = (body, box = 24) =>
  `<svg class="st-i" viewBox="0 0 ${box} ${box}" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`;

export const ICON = {
  compose: svg('<path d="M13 5H6a2 2 0 00-2 2v11a2 2 0 002 2h11a2 2 0 002-2v-7M17 4a2.2 2.2 0 013 3l-9 9-4 1 1-4z"/>'),
  controls: svg('<path d="M4 7h4m4 0h8M4 17h8m4 0h4"/><circle cx="10" cy="7" r="2.3"/><circle cx="14" cy="17" r="2.3"/>'),
  chat: svg('<path d="M4 5a1 1 0 011-1h14a1 1 0 011 1v11a1 1 0 01-1 1H9l-5 4z"/>'),
  queue: svg('<path d="M9 6h11M9 12h11M9 18h11M4 6h.1M4 12h.1M4 18h.1"/>'),
  usage: svg('<path d="M5 19v-6m7 6V5m7 14V9"/>'),
  expand: svg('<path d="M14 5h5v5m0-5-6 6m-3 8H5v-5m0 5 6-6"/>'),
  shrink: svg('<path d="M19 10h-5V5m0 5 6-6M5 14h5v5m0-5-6 6"/>'),
  pause: svg('<path d="M8 6v12M16 6v12" stroke-width="3"/>'),
  arrow: svg('<path d="M5 12h14m-6-6 6 6-6 6"/>'),
  code: svg('<path d="m7 7-5 5 5 5m10-10 5 5-5 5M14 4l-4 16"/>'),
  play: svg('<path d="m7 4 12 8-12 8z"/>'),
  check: svg('<path d="M5 12.5l4.5 4.5L19 7.5"/>'),
  cross: svg('<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>'),
  stop: svg('<rect x="7" y="7" width="10" height="10" rx="2" fill="currentColor" stroke="none"/>'),
  doc: svg('<path d="M7 3.5h7l4 4V20a.5.5 0 01-.5.5h-10A.5.5 0 017 20z"/><path d="M14 3.5v4h4"/>'),
  chevron: svg('<path d="M6 9l6 6 6-6"/>'),
  loop: svg('<path d="M4.5 12a7.5 7.5 0 0113-5.1L19.5 9"/><path d="M19.5 4.5V9H15"/><path d="M19.5 12a7.5 7.5 0 01-13 5.1L4.5 15"/><path d="M4.5 19.5V15H9"/>'),
  up: svg('<path d="M12 19V5.5M6 11l6-6 6 6"/>'),
  plus: svg('<path d="M12 5v14M5 12h14"/>'),
  minus: svg('<path d="M5 12h14"/>'),
  more: svg('<circle cx="5.5" cy="12" r="1.4" fill="currentColor"/><circle cx="12" cy="12" r="1.4" fill="currentColor"/><circle cx="18.5" cy="12" r="1.4" fill="currentColor"/>'),
  side: svg('<rect x="3.5" y="5" width="17" height="14" rx="3"/><path d="M14.5 5v14"/>'),
  everyone: svg('<circle cx="9" cy="9" r="3"/><path d="M3.5 19c.6-3.3 2.8-5 5.5-5s4.9 1.7 5.5 5"/><circle cx="17" cy="9.5" r="2.4"/><path d="M16 14.2c2.4.2 4 1.8 4.5 4.3"/>'),
  folder: svg('<path d="M3.5 7.5a2 2 0 012-2h3.6l2 2.2h7.4a2 2 0 012 2V17a2 2 0 01-2 2h-13a2 2 0 01-2-2z"/>'),
  flask: svg('<path d="M9.5 3.5h5M10.5 3.5v6L5.6 18a1.6 1.6 0 001.4 2.5h10a1.6 1.6 0 001.4-2.5l-4.9-8.5v-6"/><path d="M8 15h8"/>'),
  branch: svg('<circle cx="7" cy="6" r="2.2"/><circle cx="7" cy="18" r="2.2"/><circle cx="17" cy="8" r="2.2"/><path d="M7 8.2v7.6M17 10.2c0 3.4-3.6 3.2-7.6 4.6"/>'),
  clock: svg('<circle cx="12" cy="12" r="8"/><path d="M12 7.5V12l3 2"/>'),
  warn: svg('<path d="M12 4.5l8.5 14.5h-17z"/><path d="M12 10v4M12 16.6v.2"/>'),
  x: svg('<path d="M7 7l10 10M17 7L7 17"/>'),
  sidebar: svg('<rect x="3.5" y="5" width="17" height="14" rx="3"/><path d="M9.5 5v14"/>'),
  search: svg('<circle cx="11" cy="11" r="6"/><path d="M15.5 15.5L20 20"/>'),
  pin: svg('<path d="M9 4.5h6l-1 5 3 3.5H7l3-3.5z"/><path d="M12 13v6.5"/>'),
  pinned: svg('<path d="M9 4.5h6l-1 5 3 3.5H7l3-3.5z" fill="currentColor"/><path d="M12 13v6.5"/>'),
  solo: svg('<circle cx="12" cy="12" r="3.2" fill="currentColor" stroke="none"/>'),
  several: svg('<circle cx="12" cy="5.5" r="2.4" fill="currentColor" stroke="none"/><circle cx="12" cy="12" r="2.4" fill="currentColor" stroke="none"/><circle cx="12" cy="18.5" r="2.4" fill="currentColor" stroke="none"/>'),
  pair: svg('<circle cx="8" cy="12" r="3" fill="currentColor" stroke="none"/><circle cx="16" cy="12" r="3"/>'),
  team: svg('<circle cx="12" cy="6" r="2.4" fill="currentColor" stroke="none"/><circle cx="5.5" cy="17.5" r="2.2" fill="currentColor" stroke="none"/><circle cx="12" cy="17.5" r="2.2" fill="currentColor" stroke="none"/><circle cx="18.5" cy="17.5" r="2.2" fill="currentColor" stroke="none"/>'),
};

// One mark for each of the five models the app offers first, on a 24 by 24 grid.
const MARKS = {
  fable: '<path d="M12 3.5c4.2 2.6 6.2 5.5 6.2 8.7a6.2 6.2 0 01-12.4 0c0-3.2 2-6.1 6.2-8.7z" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linejoin="round"/><circle cx="12" cy="13" r="2.3" fill="currentColor"/>',
  opus: '<circle cx="12" cy="12" r="7.2" fill="none" stroke="currentColor" stroke-width="2.2"/><circle cx="12" cy="12" r="2.6" fill="currentColor"/>',
  sonnet: '<path d="M4.5 9.5c2.5-3 5-3 7.5 0s5 3 7.5 0M4.5 15.5c2.5-3 5-3 7.5 0s5 3 7.5 0" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/>',
  haiku: '<path d="M7.5 7h9M5 12h14M7.5 17h9" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round"/>',
  astra: '<path d="M12 3.2l2.1 6.7 6.7 2.1-6.7 2.1L12 20.8l-2.1-6.7L3.2 12l6.7-2.1z" fill="currentColor"/>',
  sol: '<circle cx="12" cy="12" r="4.1" fill="currentColor"/><path d="M12 2.8v3M12 18.2v3M2.8 12h3M18.2 12h3M5.5 5.5l2.1 2.1M16.4 16.4l2.1 2.1M18.5 5.5l-2.1 2.1M7.6 16.4l-2.1 2.1" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
  plain: '<rect x="7" y="7" width="10" height="10" rx="2.5" fill="currentColor"/>',
  you: '<circle cx="12" cy="8.6" r="3.6" fill="currentColor"/><path d="M4.8 20c.7-4 3.6-6 7.2-6s6.5 2 7.2 6" fill="currentColor"/>',
};

export function avatar(who, size = 20) {
  const key = who === "you" ? "you" : MARKS[who.key] ? who.key : "plain";
  const colour = key === "you" ? "var(--st-fg3)" : `var(--ag-${key})`;
  const ink = key === "you" ? "var(--st-bg)" : `var(--ag-${key}-ink)`;
  const name = key === "you" ? "You" : who.name;
  return `<span class="st-av" role="img" aria-label="${esc(name)}" title="${esc(name)}" style="width:${size}px;height:${size}px;--st-av-bg:${colour};--st-av-ink:${ink}"><svg viewBox="0 0 24 24" aria-hidden="true">${MARKS[key]}</svg></span>`;
}

function ring(size, level) {
  const radius = size / 2 - 2;
  const around = 2 * Math.PI * radius;
  const part = around / 3 - 5;
  let arcs = "";
  for (let index = 0; index < 3; index += 1) {
    arcs += `<circle cx="${size / 2}" cy="${size / 2}" r="${radius}" fill="none" stroke-width="2.4" stroke-linecap="round" stroke-dasharray="${part.toFixed(1)} ${around.toFixed(1)}" transform="rotate(${-84 + index * 120} ${size / 2} ${size / 2})"${index < level ? ' class="is-on"' : ""}/>`;
  }
  return `<svg class="st-ring" width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" aria-hidden="true">${arcs}</svg>`;
}

function mark(state) {
  if (state === "done") return `<span class="st-mark is-done">${ICON.check}</span>`;
  if (state === "failed") return `<span class="st-mark is-failed">${ICON.cross}</span>`;
  if (state === "stopped") return `<span class="st-mark">${ICON.stop}</span>`;
  if (state === "working") return '<span class="st-mark is-working"><i></i></span>';
  if (state === "waiting") return '<span class="st-mark is-waiting"><i></i></span>';
  return "";
}

const STATE_WORD = { planned: "not started", waiting: "waiting", working: "working", done: "done", failed: "failed", stopped: "stopped" };

// ---------------------------------------------------------------- one thing on the stage

function seatHTML(node, mode, context) {
  const who = node.who;
  const colour = `--st-c:var(--ag-${MARKS[who.key] ? who.key : "plain"})`;
  const state = node.state;
  if (mode === "dot") {
    return `<div class="st-dotseat is-${state}" style="${colour}" title="${esc(`${who.name} · ${node.part} · ${STATE_WORD[state] || state}`)}">${avatar(who, 22)}</div>`;
  }
  const line = node.error || node.now[node.now.length - 1] || node.said || (state === "planned" ? node.part : STATE_WORD[state] || "");
  if (mode === "line") {
    return `<div class="st-seat is-${state}" style="${colour}">${avatar(who, 26)}<div><b>${esc(who.short)}</b><small${node.error ? ' class="st-bad"' : ""}>${esc(line)}</small></div>${mark(state)}</div>`;
  }
  const hero = mode === "hero";
  const size = hero ? 44 : 34;
  const level = { low: 1, medium: 2, high: 3 }[node.effort] || 0;
  const effort = node.effort ? `Effort: ${effortName(node.effort)}` : "Effort: this model's own default";
  let body = "";
  if (node.error) body = `<div class="st-err">${esc(node.error)}</div>`;
  else if (state === "working" || (node.now.length && state !== "done")) {
    body = `<div class="st-now">${node.now.map((text) => `<div>${esc(text)}</div>`).join("")}</div>`;
  } else if (node.said) body = `<div class="st-saytx">${esc(node.said)}</div>`;
  else if (state === "planned" && context.draft) body = '<div class="st-now"><div>Ready when you start</div></div>';
  return `<div class="st-tile is-${state}${state === "working" ? " is-live" : ""}${hero ? " is-hero" : ""}" style="${colour}">
    <div class="st-top"><span class="st-ringb" title="${esc(effort)}">${ring(size + 12, level)}${avatar(who, size)}<span class="st-halo"></span></span>
    <div class="st-idt"><div class="st-name">${esc(who.name)}</div><div class="st-part" title="${esc(node.part)}">${esc(node.part)}</div></div>${mark(state)}</div>${body}</div>${stick(node)}`;
}

// The newest thing said to this agent, standing on its tile until the run answers for it.
function stick(node) {
  const notes = (node.notes || []).filter((note) => !note.setting);
  const waiting = node.waiting || [];
  if (notes.length) {
    const note = notes[notes.length - 1];
    const who = note.responderShort || node.who.short;
    const words = {
      sent: `Sent · waiting for ${who}`,
      delivered: `${node.who.short} reads this before its next round`,
      received: `Received by ${who}${note.step ? ` (${note.step})` : ""}`,
      answered: `Answered by ${who}: ${note.reply || "see inspector"}`,
      read: note.round ? `Read in round ${note.round}` : "Read",
      missed: "Not read: it had finished",
      refused: "Could not be done",
    };
    const more = notes.length > 1 ? ` · ${notes.length} notes` : "";
    const pending = note.state === "delivered" || note.state === "sent";
    return `<div class="st-stick${pending ? "" : " is-read"}${note.state === "answered" ? " is-answered" : ""}" title="${esc(note.reply || note.text)}"><i></i><span>${esc(words[note.state] || note.state)}${more}</span></div>`;
  }
  const change = waiting.find((item) => item.kind !== "stop");
  if (change) {
    const what = change.kind === "effort" ? `${effortName(change.value) || "Default"} effort` : change.kind === "model" ? "A new model" : "A new reviewer";
    return `<div class="st-stick"><i></i><span>${esc(what)} from its next round</span></div>`;
  }
  return "";
}

function testsHTML(node, mode, context) {
  const bad = node.results.filter((result) => result.status !== "PASS");
  let summary = "";
  if (node.state === "running") summary = '<span class="st-spin"></span> running';
  else if (node.state === "passing") summary = `<span class="st-good" style="display:contents">${ICON.check}</span> ${node.results.length > 1 ? "all pass" : "pass"}`;
  else if (node.state === "failing") summary = `<span class="st-bad" style="display:contents">${ICON.cross}</span> ${bad.length} failing`;
  if (mode === "line") {
    return `<div class="st-card st-tests is-line${node.state === "none" ? " is-none" : ""}"><span class="st-tm">${summary || esc(plural(node.names.length, "check"))}</span></div>`;
  }
  if (node.state === "none") {
    const names = node.names.slice(0, 3).map((name) => `<div><span>${esc(name)}</span></div>`).join("");
    return `<div class="st-card st-tests is-none"><div class="st-ch">${ICON.flask}${context.draft ? "Must pass" : "Tests"}</div><div class="st-cks st-dim">${names || "<div><span>no checks</span></div>"}</div></div>`;
  }
  if (node.counts && node.state !== "running") {
    return `<div class="st-card st-tests"><div class="st-big">${node.counts.passed}</div><span>of ${node.counts.total} tests</span><div class="st-tm">${summary}</div></div>`;
  }
  const rows = (node.results.length ? node.results : node.names.map((name) => ({ name, status: "" })))
    .slice(0, 4)
    .map((result) => `<div>${result.status === "PASS" ? `<span class="st-good" style="display:contents">${ICON.check}</span>` : result.status ? `<span class="st-bad" style="display:contents">${ICON.cross}</span>` : ""}<span>${esc(result.name)}</span></div>`)
    .join("");
  const more = node.state === "running" || node.results.length > 1 ? `<div class="st-tm">${summary}</div>` : "";
  return `<div class="st-card st-tests"><div class="st-ch">${ICON.flask}Tests</div><div class="st-cks">${rows}</div>${more}</div>`;
}

function resultHTML(node, context) {
  if (node.state === "open") {
    const head = context.draft ? (node.count > 1 ? "First to pass wins" : "Done when it passes") : node.count > 1 ? "The first to pass is chosen" : "Waiting for it to pass";
    const judged = `${plural(node.checks, "check")}${node.reviewed ? ", then a review" : ""}`;
    return `<div class="st-slot"><b>${head}</b><span>${judged}. Your files stay as they are until you keep a result.</span></div>`;
  }
  const kept = context.kept;
  if (node.state === "chosen") {
    const size = context.stat ? context.stat : node.files === null ? "" : plural(node.files, "file") + " changed";
    const keep = kept ? `<span class="st-btn is-done">${ICON.check} Kept</span>` : context.canAccept ? `<button class="st-btn is-main" data-act="keep" data-run="${esc(context.run)}" data-revision="${esc(context.revision)}">Keep</button>` : "";
    return `<div class="st-card st-result"><h5><span class="st-good" style="display:contents">${ICON.check}</span>${esc(node.title)}</h5><p>${esc(size)}${size ? ". " : ""}${kept ? "It is in your project now." : "Waiting on its own branch; your files are untouched."}</p><div class="st-prow"><button class="st-btn" data-act="change" data-take="${esc(node.take)}">See the change</button>${keep}</div></div>`;
  }
  const look = node.take ? `<div class="st-prow"><button class="st-btn" data-act="change" data-take="${esc(node.take)}">See what it did</button></div>` : "";
  return `<div class="st-card st-result is-none"><h5>${esc(node.head || (node.stopped ? "Stopped" : "Nothing passed"))}</h5><p>${esc(node.why)}</p>${look}</div>`;
}

function groupHTML(node, mode, context) {
  const folded = mode === "folded";
  const seats = context.seatsOf(node);
  const counts = { done: 0, working: 0, failed: 0 };
  for (const one of seats) if (one.state in counts) counts[one.state] += 1;
  let status = "";
  let tone = "";
  let caption = "";
  if (node.type === "take") {
    caption = node.round ? (node.rounds ? `round ${node.round} of ${node.rounds}` : `round ${node.round}`) : "";
    const words = {
      waiting: "waiting",
      building: '<i class="st-dotlive"></i> building',
      testing: '<i class="st-dotlive"></i> tests running',
      reviewing: '<i class="st-dotlive"></i> in review',
      back: '<i class="st-dotlive"></i> going back',
      passed: `${ICON.check} passed`,
      failing: "did not pass",
      stopped: "stopped",
      paused: "paused",
      beaten: "stopped: another take passed first",
    };
    status = words[node.phase] || "";
    tone = node.phase === "passed" ? "is-good" : node.phase === "failing" ? "is-bad" : "";
    // A take that is at work can be stopped on its own; the rest carry on.
    const busy = ["building", "testing", "reviewing", "back", "waiting"].includes(node.phase);
    if (context.live && busy && context.takes > 1) {
      status += node.stopping ? " · stopping…" : ` <button data-act="stop-take" data-take="${esc(node.id)}" title="Stop this take; the others carry on">Stop</button>`;
    }
  } else {
    const parts = [];
    if (counts.working) parts.push(`${counts.working} working`);
    if (counts.failed) parts.push(`${counts.failed} failed`);
    if (counts.done) parts.push(`${counts.done}/${seats.length} done`);
    caption = parts.length ? "" : plural(seats.length, "agent");
    status = parts.join(" · ");
    tone = counts.failed ? "is-bad" : counts.done === seats.length && seats.length ? "is-good" : "";
  }
  const head = `<div class="st-rh"><button class="st-fold" data-act="fold" data-id="${esc(node.id)}" title="${folded ? "Show everyone" : "Fold away"}">${ICON.chevron}</button><b>${esc(node.title)}</b><span>${esc(caption)}</span><span class="st-rs ${tone}">${status}</span></div>`;
  if (!folded) return `<div class="st-region${node.chosen ? " is-chosen" : ""}${node.phase === "beaten" || node.phase === "stopped" ? " is-dim" : ""}">${head}</div>`;
  const faces = [];
  const seen = new Set();
  for (const one of seats) {
    if (seen.has(one.who.key) || faces.length >= 5) continue;
    seen.add(one.who.key);
    faces.push(avatar(one.who, 20));
  }
  const share = (count) => (seats.length ? (count / seats.length) * 100 : 0);
  return `<div class="st-region is-folded${node.chosen ? " is-chosen" : ""}" data-act="fold" data-id="${esc(node.id)}">${head}<div class="st-fsum"><span class="st-cluster">${faces.join("")}</span><span>${plural(seats.length, "agent")}</span><span class="st-meter"><i class="is-done" style="width:${share(counts.done)}%"></i><i class="is-working" style="width:${share(counts.working)}%"></i><i class="is-failed" style="width:${share(counts.failed)}%"></i></span></div></div>`;
}

function nodeHTML(box, context) {
  const node = box.node;
  switch (node.kind) {
    case "step": {
      const { step, routes } = node;
      const mark = step.model ? avatar(person(step.model), 24) : step.command != null ? ICON.flask : ICON.branch;
      const lines = routes.map((route) => `<span class="${route.fails ? "is-fail" : ""}">${esc(route.text)}</span>`).join("");
      return `<button class="st-card st-wstep" title="${esc(node.detail)}">
        <span class="st-ch">${mark}<b>${esc(step.id)}</b><em>${esc(step.kind)}</em></span>
        <span class="st-wdetail">${esc(node.detail)}</span>${lines || "<span>End</span>"}
        <span class="st-port" data-port="out" title="Drag to connect to another step" aria-label="Connect ${esc(step.id)} to another step"></span></button>`;
    }
    case "seat":
      return seatHTML(node, box.mode, context);
    case "group":
      return groupHTML(node, box.mode, context);
    case "tests":
      return testsHTML(node, box.mode, context);
    case "you":
      return node.text
        ? `<div class="st-you"><div class="st-who">${avatar("you", 18)}<b>You</b></div><p>${esc(node.text)}</p></div>`
        : `<div class="st-you is-blank"><div class="st-who">${avatar("you", 18)}<b>You</b></div><p>Say what you want done, below. The team on the right would do it.</p></div>`;
    case "plan": {
      const points = node.points.slice(0, 3).map((point) => `<li><span>${esc(point)}</span></li>`).join("");
      const count = node.points.length ? `<em>${plural(node.points.length, "point")}</em>` : "";
      return `<div class="st-card st-plan"><div class="st-ch">${ICON.doc}The plan${count}</div>${points ? `<ol>${points}</ol>` : `<p>${esc(node.text.trim())}</p>`}</div>`;
    }
    case "result":
      return resultHTML(node, context);
    case "answer": {
      if (node.state === "open") return `<div class="st-slot"><b>The answer</b><span>${esc(node.waits || "Written when the reports are in.")}</span></div>`;
      const checks = node.checks.map((check) => `<div>${check.status === "PASS" ? `<span class="st-good" style="display:contents">${ICON.check}</span>` : `<span class="st-bad" style="display:contents">${ICON.cross}</span>`}<span>${esc(check.name)}</span></div>`).join("");
      // A workflow says whether its answer was verified; nothing else puts a tick on it.
      const stamp = node.stamp ? `<div class="st-cks st-dim"><div><span>${esc(node.stamp)}</span></div></div>` : "";
      return `<div class="st-card st-answer${node.verified ? " is-verified" : ""}"><div class="st-ch">${ICON.doc}${node.verified ? "The answer, verified" : "The answer"}<em>${esc(node.by)}</em></div><p>${esc(node.text || (node.state === "stopped" ? "Stopped before an answer was written." : "No answer was written."))}</p>${checks ? `<div class="st-cks">${checks}</div>` : ""}${stamp}</div>`;
    }
    case "note": {
      const actions = (node.actions || []).map((action) => `<button class="st-btn${action.main ? " is-main" : ""}${action.stop ? " is-stop" : ""}" data-act="${esc(action.act)}"${action.step ? ` data-step="${esc(action.step)}"` : ""}>${esc(action.label)}</button>`).join("");
      return `<div class="st-note${node.warm ? " is-warm" : ""}"><div class="st-nh">${ICON[node.icon] || ""}${esc(node.title)}</div><p>${esc(node.text)}</p>${actions ? `<div class="st-prow">${actions}</div>` : ""}</div>`;
    }
    case "review":
      return `<div class="st-card st-rv is-still" title="${esc(node.text)}"><div class="st-ch"><span class="st-bad" style="display:contents">${ICON.loop}</span>Sent back<em>round ${node.round}</em></div><p>${esc(node.text)}</p></div>`;
    default:
      return "";
  }
}

// ---------------------------------------------------------------- the surface

export class Stage {
  constructor(root, handlers) {
    this.root = root;
    this.handlers = handlers;
    this.surface = root.querySelector("[data-el=surface]");
    this.world = root.querySelector("[data-el=world]");
    this.strokes = root.querySelector("[data-el=strokes]");
    this.elements = new Map(); // id -> {el, html}
    this.view = { k: 1, x: 0, y: 0 };
    this.moved = false; // the person has panned or zoomed, so stop refitting for them
    this.placed = null;
    this.selected = "";
    this.context = {};
    this._wire();
  }

  // The part of the window nothing floats over: where the picture should sit. The inspector
  // is left out when fitting, so that opening it does not shrink everything; the thing it is
  // about is slid into view instead (see reveal).
  free(besideInspector = false) {
    const rect = this.root.getBoundingClientRect();
    const style = getComputedStyle(this.root);
    const left = parseFloat(style.getPropertyValue("--st-left")) || 0;
    const inset = parseFloat(style.getPropertyValue("--st-right")) || 0;
    // In a wide window the picture is fitted beside the inspector. In a narrow one that
    // would make everything tiny, so the inspector lies over it instead.
    const roomy = rect.width - left - inset - 40 >= 560;
    const right = besideInspector || roomy ? inset : 0;
    // Whatever floats at the foot (the tray of models, the say bar and its hint) is left clear.
    const dock = this.root.querySelector(".st-dock");
    const foot = (dock ? dock.offsetHeight : 58) + 30;
    const tools = this.root.querySelector("[data-el=tools]");
    const top = 62 + (tools?.offsetHeight || 0);
    return { x: left + 20, y: top, w: Math.max(80, rect.width - left - right - 40), h: Math.max(80, rect.height - top - foot) };
  }

  setGraph(graph, context = {}) {
    const free = this.free();
    this.graph = graph;
    this.context = { ...context, seatsOf: (group) => seatsIn(group) };
    this.placed = layout(graph, { folded: context.folded, density: context.density, free: { w: free.w, h: free.h } });
    // A room that has just been opened appears in place; after that the picture glides.
    const opening = this.elements.size === 0;
    // Whenever the picture changes shape it is fitted to the window again. Moving about by
    // hand lasts only while the picture stays as it is.
    const size = `${Math.round(this.placed.width)}x${Math.round(this.placed.height)}`;
    const reshaped = size !== this.size;
    this.size = size;
    this._draw();
    if (!context.keepView && (!this.moved || reshaped || context.refit)) this.fitAll(Boolean(context.instant) || opening);
  }

  _draw() {
    const { boxes, strokes, loops } = this.placed;
    const alive = new Set();
    const first = this.elements.size === 0;
    for (const box of boxes) {
      alive.add(box.id);
      const html = box.mode === "bare" ? "" : nodeHTML(box, this.context);
      let entry = this.elements.get(box.id);
      if (!entry) {
        const el = document.createElement("div");
        el.className = `st-n${first ? "" : " is-new"}`;
        el.dataset.id = box.id;
        el.dataset.kind = box.kind;
        this.world.appendChild(el);
        entry = { el, html: "" };
        this.elements.set(box.id, entry);
      }
      const { el } = entry;
      el.style.transform = `translate(${box.x}px, ${box.y}px)`;
      el.style.width = `${box.w}px`;
      el.style.height = `${box.h}px`;
      el.style.zIndex = String(box.depth + 1);
      el.dataset.mode = box.mode;
      if (entry.html !== html) {
        el.innerHTML = html;
        entry.html = html;
      }
      el.classList.toggle("is-sel", box.id === this.selected);
    }
    for (const loop of loops) {
      const id = loop.id;
      alive.add(id);
      const group = this.placed.byId.get(loop.group).node;
      const on = group.phase === "back" || (group.round > 1 && ["building", "testing", "reviewing"].includes(group.phase));
      let text = "";
      if (this.context.draft) text = `Fails go back · up to ${plural(group.rounds, "round")}`;
      else if (group.back) text = `${group.back} · round ${group.round} of ${group.rounds}`;
      else text = group.round ? `Round ${group.round} of ${group.rounds}` : `Up to ${plural(group.rounds, "round")}`;
      const tag = this.context.draft ? "button" : "span";
      const html = `<${tag} class="st-loop${on ? " is-on" : ""}"${this.context.draft ? ' data-act="rounds" title="Change how many rounds"' : ""}>${ICON.loop}${esc(text)}</${tag}>`;
      let entry = this.elements.get(id);
      if (!entry) {
        const el = document.createElement("div");
        el.className = "st-n";
        el.dataset.kind = "loop";
        this.world.appendChild(el);
        entry = { el, html: "" };
        this.elements.set(id, entry);
      }
      entry.el.style.transform = `translate(${loop.label.x}px, ${loop.label.y}px)`;
      entry.el.style.zIndex = "9";
      if (entry.html !== html) {
        entry.el.innerHTML = html;
        entry.html = html;
      }
      loop.on = on;
    }
    for (const [id, entry] of this.elements) {
      if (alive.has(id)) continue;
      entry.el.remove();
      this.elements.delete(id);
    }
    const live = (stroke) => {
      const to = this.placed.byId.get(stroke.to);
      return to && to.node.kind === "group" && ["building", "testing", "reviewing", "working"].includes(to.node.phase);
    };
    this.strokes.innerHTML =
      strokes.map((stroke) => `<path d="${stroke.d}" class="${stroke.kind === "chosen" ? "is-chosen" : stroke.kind === "fail" ? "is-fail" : live(stroke) ? "is-on" : ""}"/>`).join("") +
      loops.map((loop) => `<path d="${loop.d}" class="is-loop${loop.on ? " is-on" : ""}"/><path class="is-tip${loop.on ? " is-on" : ""}" d="M${loop.tip.x - 4} ${loop.tip.y + 5}L${loop.tip.x} ${loop.tip.y}L${loop.tip.x + 4} ${loop.tip.y + 5}"/>`).join("");
  }

  select(id) {
    this.selected = id || "";
    for (const [key, entry] of this.elements) entry.el.classList.toggle("is-sel", key === this.selected);
  }

  apply(instant) {
    this.world.classList.toggle("is-glide", !instant);
    this.world.style.transition = instant ? "none" : "transform 0.5s cubic-bezier(0.3, 0.72, 0.2, 1)";
    this.world.style.transform = `translate(${this.view.x}px, ${this.view.y}px) scale(${this.view.k})`;
    this.surface.style.backgroundSize = `${24 * this.view.k}px ${24 * this.view.k}px`;
    this.surface.style.backgroundPosition = `${this.view.x}px ${this.view.y}px`;
    this.handlers.zoomed?.(this.view.k);
  }

  fitAll(instant) {
    if (!this.placed) return;
    this.moved = false;
    this.view = fit(this.placed, this.free());
    this.apply(instant);
  }

  zoomBy(factor, at) {
    const rect = this.root.getBoundingClientRect();
    const free = this.free();
    const point = at ? { x: at.x - rect.left, y: at.y - rect.top } : { x: free.x + free.w / 2, y: free.y + free.h / 2 };
    const k = Math.min(2.5, Math.max(0.12, this.view.k * factor));
    const ratio = k / this.view.k;
    this.view = { k, x: point.x - (point.x - this.view.x) * ratio, y: point.y - (point.y - this.view.y) * ratio };
    this.moved = true;
    this.apply(Boolean(at));
  }

  zoomTo(id) {
    const box = this.placed && this.placed.byId.get(id);
    if (!box) return;
    const free = this.free();
    const view = fit({ width: box.w, height: box.h }, free, [0.2, 1.4]);
    this.view = { k: view.k, x: view.x - box.x * view.k, y: view.y - box.y * view.k };
    this.moved = true;
    this.apply(false);
  }

  // Slide the picture, at the size it has, until this thing is inside the free part of the window.
  reveal(id) {
    const box = this.placed && this.placed.byId.get(id);
    if (!box) return;
    const free = this.free(true);
    const { k } = this.view;
    const left = this.view.x + box.x * k;
    const top = this.view.y + box.y * k;
    let dx = 0;
    let dy = 0;
    if (left < free.x) dx = free.x - left;
    else if (left + box.w * k > free.x + free.w) dx = free.x + free.w - (left + box.w * k);
    if (top < free.y) dy = free.y - top;
    else if (top + box.h * k > free.y + free.h) dy = free.y + free.h - (top + box.h * k);
    if (!dx && !dy) return;
    this.view = { k, x: this.view.x + dx, y: this.view.y + dy };
    this.apply(false);
  }

  // What is under a point of the window: the id of a thing on the stage, or "".
  hit(x, y) {
    const el = document.elementFromPoint(x, y);
    const node = el && el.closest(".st-n");
    return node && node.dataset.id ? { id: node.dataset.id, kind: node.dataset.kind } : null;
  }

  mark(id) {
    for (const [key, entry] of this.elements) entry.el.classList.toggle("is-drop", key === id);
  }

  _worldPoint(clientX, clientY) {
    const rect = this.root.getBoundingClientRect();
    return {
      x: (clientX - rect.left - this.view.x) / this.view.k,
      y: (clientY - rect.top - this.view.y) / this.view.k,
    };
  }

  _wire() {
    let drag = null;
    let suppressClick = false;
    this.world.addEventListener("pointerdown", (event) => {
      if (event.button !== 0 || !this.context.draft) return;
      const port = event.target.closest("[data-port=out]");
      const stepEl = event.target.closest(".st-n[data-kind=step]");
      if (!stepEl || !stepEl.dataset.id) return;
      const box = this.placed && this.placed.byId.get(stepEl.dataset.id);
      if (!box) return;
      if (port) {
        event.stopPropagation();
        event.preventDefault();
        const fromId = stepEl.dataset.id;
        const x1 = box.x + box.w;
        const y1 = box.y + box.h / 2;
        const draftPath = document.createElementNS(this.strokes.namespaceURI, "path");
        draftPath.setAttribute("class", "is-draft-edge");
        this.strokes.appendChild(draftPath);
        let targetId = "";
        const moveEdge = (ev) => {
          const pt = this._worldPoint(ev.clientX, ev.clientY);
          const reach = Math.max(24, Math.abs(pt.x - x1) / 2);
          draftPath.setAttribute("d", `M${x1} ${y1} C${x1 + reach} ${y1} ${pt.x - reach} ${pt.y} ${pt.x} ${pt.y}`);
          const hit = this.hit(ev.clientX, ev.clientY);
          targetId = hit && hit.kind === "step" && hit.id !== fromId ? hit.id : "";
          this.mark(targetId);
        };
        const endEdge = (ev) => {
          window.removeEventListener("pointermove", moveEdge);
          window.removeEventListener("pointerup", endEdge);
          window.removeEventListener("pointercancel", endEdge);
          draftPath.remove();
          this.mark("");
          const hit = this.hit(ev.clientX, ev.clientY);
          const finalTarget = (hit && hit.kind === "step" && hit.id !== fromId ? hit.id : "") || targetId;
          suppressClick = true;
          setTimeout(() => { suppressClick = false; }, 0);
          if (finalTarget) this.handlers.connectSteps?.(fromId, finalTarget);
        };
        window.addEventListener("pointermove", moveEdge);
        window.addEventListener("pointerup", endEdge);
        window.addEventListener("pointercancel", endEdge);
        return;
      }

      // Pointer drag on a draft workflow step card moves the node on the canvas.
      const startX = event.clientX;
      const startY = event.clientY;
      const origX = box.x;
      const origY = box.y;
      let moved = false;
      let lastX = origX;
      let lastY = origY;
      const moveNode = (ev) => {
        const dx = ev.clientX - startX;
        const dy = ev.clientY - startY;
        if (!moved && Math.hypot(dx, dy) < 5) return;
        if (!moved) {
          moved = true;
          this.moved = true;
          stepEl.classList.add("is-dragging");
          this.handlers.beginMoveStep?.(stepEl.dataset.id);
        }
        lastX = Math.round((origX + dx / this.view.k) * 10) / 10;
        lastY = Math.round((origY + dy / this.view.k) * 10) / 10;
        this.handlers.moveStep?.(stepEl.dataset.id, lastX, lastY, false);
      };
      const endNode = () => {
        window.removeEventListener("pointermove", moveNode);
        window.removeEventListener("pointerup", endNode);
        window.removeEventListener("pointercancel", endNode);
        if (!moved) return;
        stepEl.classList.remove("is-dragging");
        suppressClick = true;
        setTimeout(() => { suppressClick = false; }, 0);
        this.handlers.moveStep?.(stepEl.dataset.id, lastX, lastY, true);
      };
      window.addEventListener("pointermove", moveNode);
      window.addEventListener("pointerup", endNode);
      window.addEventListener("pointercancel", endNode);
    });
    this.surface.addEventListener("pointerdown", (event) => {
      if (event.button !== 0) return;
      if (event.target.closest("button, [data-act], .st-tile, .st-seat, .st-dotseat, .st-card, .st-you, .st-note, .st-addseat")) return;
      drag = { x: event.clientX, y: event.clientY, vx: this.view.x, vy: this.view.y, far: false };
      this.surface.setPointerCapture(event.pointerId);
    });
    this.surface.addEventListener("pointermove", (event) => {
      if (!drag) return;
      const dx = event.clientX - drag.x;
      const dy = event.clientY - drag.y;
      if (!drag.far && Math.hypot(dx, dy) < 4) return;
      drag.far = true;
      this.surface.classList.add("is-pan");
      this.view = { ...this.view, x: drag.vx + dx, y: drag.vy + dy };
      this.moved = true;
      this.apply(true);
    });
    const end = (event) => {
      if (!drag) return;
      const moved = drag.far;
      drag = null;
      this.surface.classList.remove("is-pan");
      if (!moved && !event.target.closest(".st-n")) this.handlers.select?.("");
    };
    this.surface.addEventListener("pointerup", end);
    this.surface.addEventListener("pointercancel", end);
    this.surface.addEventListener(
      "wheel",
      (event) => {
        event.preventDefault();
        if (event.ctrlKey || event.metaKey) {
          this.zoomBy(Math.exp(-event.deltaY * 0.01), { x: event.clientX, y: event.clientY });
        } else {
          this.view = { ...this.view, x: this.view.x - event.deltaX, y: this.view.y - event.deltaY };
          this.moved = true;
          this.apply(true);
        }
      },
      { passive: false },
    );
    // A trackpad pinch in the Mac window arrives as a gesture, not as a wheel.
    let pinch = 1;
    this.surface.addEventListener("gesturestart", (event) => {
      event.preventDefault();
      pinch = 1;
    });
    this.surface.addEventListener("gesturechange", (event) => {
      event.preventDefault();
      this.zoomBy(event.scale / pinch, { x: event.clientX, y: event.clientY });
      pinch = event.scale;
    });
    this.world.addEventListener("click", (event) => {
      if (suppressClick) {
        event.stopPropagation();
        return;
      }
      const actor = event.target.closest("[data-act]");
      const node = event.target.closest(".st-n");
      if (actor) {
        event.stopPropagation();
        this.handlers.act?.(actor.dataset.act, { ...actor.dataset, node: node ? node.dataset.id : "" }, actor);
        return;
      }
      if (node && node.dataset.id) this.handlers.select?.(node.dataset.id, node);
    });
    this.world.addEventListener("dblclick", (event) => {
      const node = event.target.closest(".st-n");
      if (node && node.dataset.kind === "group") this.zoomTo(node.dataset.id);
    });
  }
}

function seatsIn(group, into = []) {
  if (group.lead) into.push(group.lead);
  for (const member of group.members) {
    if (member.kind === "seat") into.push(member);
    else if (member.kind === "group") seatsIn(member, into);
  }
  return into;
}
