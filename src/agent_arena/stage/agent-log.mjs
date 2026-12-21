// A bounded projection of the run events. Never keep a prompt, streamed text,
// tool arguments, code, output or raw provider record in this second view.
import { activity, money, person, plural, seconds } from "./people.mjs";
import { esc } from "./view.mjs";

const MAX_AGENTS = 128, MAX_EVENTS = 120, MAX_CHARS = 24000;
const clip = (s, n = 160) => typeof s !== "string" ? "" : s.length > n ? s.slice(0, n - 1) + "…" : s;
const builder = lane => `Builder ${lane.slice(1)}`;
const isLane = lane => typeof lane === "string" && /^b\d{1,2}$/.test(lane);
const valid = n => Number.isFinite(n) && n >= 0;

function participant(logs, id, lane, step, visit) {
  if (!logs.has(id)) {
    if (logs.size >= MAX_AGENTS) logs.delete(logs.keys().next().value);
    logs.set(id, { id, lane, step, visit, events: [], size: 0 });
  }
  return logs.get(id);
}

function append(actor, e, label, meta = "", detail = "") {
  const time = clip(e.time, 40);
  const size = label.length + meta.length + detail.length + time.length;
  actor.events.push({ time, label, meta, detail, size });
  actor.size += size;
  while (actor.size > MAX_CHARS || actor.events.length > MAX_EVENTS) {
    actor.size -= actor.events.shift().size;
    actor.trimmed = true;
  }
}

// Operator receipts can precede agent_started. Use the same lane.step-visit id
// as the engine until then. A reviewer in a builder's lane has a separate log.
function forStep(logs, lane, step, visit) {
  const match = [...logs.values()].findLast(a => a.lane === lane &&
    (step ? a.step === step : a.builder) && (!visit || a.visit === visit));
  if (match) return match;
  const name = step || "build", n = visit || 1;
  return participant(logs, `${lane && lane + "."}${name}-${n}`, lane, name, n);
}

function note(logs, e) {
  if (e.what === "team_message" || e.what === "team_read") {
    // Older workers included the lanes only in this controller-generated prefix.
    const body = clip(e.message, 640);
    const old = /^Builder (\d+) to Builder (\d+) · /.exec(body);
    const from = e.sender ?? (old && "b" + old[1]), to = e.recipient ?? (old && "b" + old[2]);
    if (!isLane(from) || !isLane(to) || from === to) return;
    const id = Number.isSafeInteger(e.message_id) ? ` #${e.message_id}` : "";
    const sent = e.what === "team_message";
    const text = sent ? body.slice(old?.[0].length || 0) : "";
    append(forStep(logs, from), e, sent ? `Sent note${id} to ${builder(to)}` :
      `${builder(to)} retrieved note${id}`, "", text);
    append(forStep(logs, to), e, sent ? `Note${id} from ${builder(from)}` :
      `Retrieved note${id} from ${builder(from)}`, "", text);
    return;
  }
  const step = clip(e.step), lane = clip(e.seat || e.lane).replace(/^trunk$/, "");
  const visit = Number.isSafeInteger(e.visit) ? e.visit : 0;
  if (!step) return;
  if ((e.what === "scope" || e.warning === "undeclared") && Array.isArray(e.paths)) {
    const outside = Array.isArray(e.outside) && e.outside.length;
    const paths = outside ? e.outside : e.paths;
    const label = outside || e.warning === "undeclared" ? "Edited outside the assignment" :
      e.paths.length ? plural(e.paths.length, "file") + " changed" : "No files changed";
    const files = paths.slice(0, 6).map(p => clip(p)).join("\n");
    append(forStep(logs, lane, step, visit), e, label, clip(e.revision).slice(0, 8),
      paths.length > 6 ? files + "\n…" : files);
  } else if (e.re && (e.state === "received" || e.state === "answered")) {
    const reply = e.state === "answered";
    if (reply && e.evidence?.type === "build") {
      // Historical workers repeated the build summary for every steering note.
      try { if (!JSON.parse(clip(e.raw, 16000))?.reply) return; } catch { return; }
    }
    append(forStep(logs, lane, step, visit), e, reply ? "Replied to your note" :
      "Received your note", "", clip(e.message, 1200));
  }
}

function usage(e) {
  const calls = Array.isArray(e.calls) ? e.calls : [];
  const parts = [];
  if (valid(e.duration_seconds)) parts.push(e.duration_seconds < 1 ? "<1 s" : seconds(e.duration_seconds));
  if (calls.length) {
    const reported = calls.every(c => c?.model_source === "reported" && c.model &&
      c.model === calls[0].model);
    if (reported) parts.push("Reported " + clip(calls[0].model));
    if (calls.every(c => valid(c?.input))) {
      const total = calls.reduce((sum, c) => sum + c.input + (c.input_includes_cache_read ? 0 :
        (valid(c.cache_read) ? c.cache_read : 0) + (valid(c.cache_write) ? c.cache_write : 0)), 0);
      parts.push(`${total} tokens in`);
    }
    if (calls.every(c => valid(c?.output))) {
      parts.push(`${calls.reduce((sum, c) => sum + c.output, 0)} tokens out`);
    }
  }
  parts.push(money(e.cost_usd, e.cost_source === "table") || "Cost unknown");
  return parts.join(" · ");
}

export function recordAgentEvent(logs, e) {
  if (!e || typeof e.agent !== "string" || !e.agent || e.agent.length > 160) return;
  if (e.agent === "run") {
    if (e.kind === "note") note(logs, e);
    return;
  }
  if (e.kind === "agent_started") {
    const lane = clip(e.lane) || e.agent.match(/^(b\d+)(?:\.|$)/)?.[1] || "";
    const step = clip(e.step) || e.agent.split(".").at(-1).replace(/-\d+$/, "");
    const a = participant(logs, e.agent, lane, step, Number.isSafeInteger(e.visit) ? e.visit : 1);
    a.builder = isLane(lane) && (step === "build" || e.access === "write" || !e.step && !step.startsWith("review"));
    const pending = logs.get(`${lane}.build-1`);
    if (a.builder && pending && !pending.title && pending !== a) {
      // A peer can send before a custom-named build step identifies itself.
      for (const ev of pending.events) append(a, ev, ev.label, ev.meta, ev.detail);
      logs.delete(pending.id);
    }
    a.title = a.builder ? builder(lane) : step === "review" ? "Reviewer" : step === "plan" ? "Planner" : e.agent;
    const provider = clip(e.provider), model = clip(e.model);
    const name = clip(person([provider, model].filter(Boolean).join(":")).name);
    a.requested = model ? "Requested " + (name.includes(model) ? name : `${name} · ${model}`) : name;
    append(a, e, "Started", a.requested);
    return;
  }
  const a = logs.get(e.agent);
  if (!a) return;
  if (e.kind === "tool") {
    const name = clip(e.name, 64);
    append(a, e, /^(read|edit|write|multiedit|grep|glob|bash|shell|thinking)$/i.test(name) ?
      activity(name) : "Used a tool");
  } else if (e.kind === "code") {
    append(a, e, "Ran code", Number.isSafeInteger(e.exit_code) ? `Exit ${e.exit_code}` : "");
  } else if (e.kind === "agent_finished") {
    append(a, e, e.ok ? "Agent response" : e.error === "stopped" ? "Stopped" : "Failed", usage(e), clip(e.text, 12000));
  }
}

export function renderAgentLogs(logs, selected = "") {
  const agents = [...logs.values()].filter(a => a.title);
  if (!agents.length) return "";
  const current = agents.find(a => a.id === selected) || agents[0];
  const tabs = agents.map(a => {
    const repeated = agents.some(other => other !== a && other.title === a.title);
    const name = repeated ? `${a.title} · ${a.id}` : a.title;
    return `<button class="agent-tab" type="button" data-log-agent="${esc(a.id)}"
      aria-pressed="${a === current}">${esc(name)}</button>`;
  }).join("");
  const rows = current.events.map(({ time, label, meta, detail }) =>
    `<li class="agent-event"><time datetime="${esc(time)}">${esc(time.match(/\d\d:\d\d:\d\d/)?.[0])}</time>
      <div><strong>${esc(label)}</strong>${meta ? `<small class="agent-meta">${esc(meta)}</small>` : ""}
      ${detail ? `<p class="agent-detail">${esc(detail)}</p>` : ""}</div></li>`).join("");
  return `<div class="agent-log"><div class="agent-tabs" role="group" aria-label="Choose an agent">${tabs}</div>
    ${logs.size >= MAX_AGENTS ? `<small>Showing up to ${MAX_AGENTS} agents.</small>` : ""}
    ${current.trimmed ? `<small>${esc(current.requested)} · Earlier activity omitted from this view.</small>` : ""}
    <ol class="agent-events" aria-label="${esc(current.title)} activity">${rows}</ol></div>`;
}
