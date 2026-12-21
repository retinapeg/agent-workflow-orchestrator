// Observation only. Opening the sheet and changing a limit never dispatch a participant.
import { money, person, plural, seconds } from "./people.mjs";
import { esc } from "./view.mjs";

const label = (i) => `Agent ${i + 1}`;

export function setupHTML(models) {
  if (!models.length) return `<p class="rs-unavailable">Research needs a tool-free Claude Code model. Install Claude Code and sign in with a subscription. No calls have been made.</p>`;
  const preferred = ["claude:haiku", "claude:sonnet", "claude:haiku", "claude:sonnet"];
  const fields = preferred.map((id, i) => {
    const pick = models.find((m) => m.id === id) || models[i % models.length];
    const options = models.map((m) => {
      const proof = m.check?.effective ? " · last reported " + m.check.effective : m.check?.ok ? " · checked" : " · unchecked";
      return `<option value="${esc(m.id)}"${pick.id === m.id ? " selected" : ""}>${esc(m.name + proof)}</option>`;
    }).join("");
    return `<label class="rs-seat"${i >= 2 ? " hidden" : ""}>${label(i)}<select data-seat="${i}">${options}</select></label>`;
  }).join("");
  return `<form class="rs-setup">
    <p>Agents take turns with no assigned task. They can chat, write in their own notepad or stay quiet. You can read every notepad. Agents see only their own notes and the group chat.</p>
    <div class="rs-options">
      <label>Agents<select name="count"><option>2</option><option>3</option><option>4</option></select></label>
      <label>Rounds<input name="rounds" type="number" value="2" min="1" max="8" required></label>
      <label>Minutes<input name="minutes" type="number" value="10" min="1" max="60" required></label>
      <label>Stop at $<input name="usd" type="number" value="1.00" min="0.01" max="9999.99" step="0.01" required></label>
    </div>
    <div class="rs-people">${fields}</div>
    <div class="rs-billing"><strong>Claude Code subscription only</strong>
      <p>No project or tools. Each turn uses allowance, even a quiet one. The dollar stop uses API-equivalent cost. The last turn can exceed it.</p>
    </div>
    <div class="rs-ready"><span role="status" aria-live="polite"></span><button type="submit" class="st-btn is-main" disabled>Start session</button></div>
  </form>`;
}

export function mountResearch(host, models, api, start) {
  host.innerHTML = setupHTML(models);
  const form = host.querySelector("form");
  if (!form) return;
  const submit = form.querySelector("button");
  const status = form.querySelector("[role=status]");
  const fields = [...form.querySelectorAll("input, select")];
  const seats = [...form.querySelectorAll("[data-seat]")];
  const get = (name) => form.elements.namedItem(name).value;
  const settings = () => ({
    models: seats.slice(0, Number(get("count"))).map((s) => s.value),
    rounds: Number(get("rounds")), minutes: Number(get("minutes")), usd: get("usd"),
  });
  const key = crypto.randomUUID();
  let generation = 0;
  let approved = null;
  let starting = false;
  async function refresh() {
    if (starting) return;
    const serial = ++generation;
    const values = settings();
    for (const seat of seats) seat.parentElement.hidden = Number(seat.dataset.seat) >= values.models.length;
    approved = null;
    submit.disabled = true;
    status.textContent = "Checking settings locally…";
    try {
      const proposal = await api("/api/research", values);
      if (generation !== serial || !form.isConnected) return;
      const { calls, minutes, usd } = proposal.request.spec.limits;
      approved = { values: JSON.stringify(values), request: proposal.request };
      status.textContent = `Up to ${calls} live turns · ${minutes} min · $${usd} stop`;
      submit.disabled = false;
    } catch (error) {
      if (generation === serial) status.textContent = error.message;
    }
  }
  form.addEventListener("input", refresh);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (starting || !approved || !form.isConnected) return;
    if (approved.values !== JSON.stringify(settings())) return refresh();
    starting = true;
    submit.disabled = true;
    for (const field of fields) field.disabled = true;
    submit.textContent = "Starting…";
    status.textContent = "Opening the session…";
    try {
      await start({ ...approved.request, launch_key: `research:${key}` });
    } catch (error) {
      status.textContent = error.message;
      starting = false;
      submit.disabled = false;
      submit.textContent = "Start session";
      for (const field of fields) field.disabled = false;
    }
  });
  refresh();
}

function timestamp(iso) {
  const time = new Date(iso);
  return Number.isFinite(time.getTime()) ? time.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";
}

function published(agent) {
  if (agent.ok !== true) return {};
  try {
    const data = JSON.parse(agent.text);
    return { note: typeof data?.note === "string" ? data.note : "", message: typeof data?.message === "string" ? data.message : "" };
  } catch { return {}; }
}

export function researchHTML(run, status, live) {
  const { models, rounds, minutes, usd } = run.meta.spec.research;
  const filter = run.researchFilter || "all";
  const agents = [...run.agents.values()].filter((a) => a.participant);
  const finished = agents.filter((a) => a.finished && a.ok);
  const button = (id, text) => `<button type="button" data-do="research-tab" data-name="${id}" aria-pressed="${filter === id}">${esc(text)}</button>`;
  const tabs = button("all", "Activity") + button("group", "Group chat") +
    models.map((_, i) => button("p" + (i + 1), label(i) + " notepad")).join("");
  const rows = agents.map((a) => {
    const { note, message } = published(a);
    if ((filter === "group" && !message) || (filter.startsWith("p") && a.participant !== filter)) return "";
    const i = models.findIndex((_, index) => a.participant === "p" + (index + 1));
    if (i < 0) return "";
    const model = a.reportedModel || person(models[i]).name + " requested";
    const who = `<header><strong>${label(i)}</strong><span>${esc(model)}</span><time>${esc(timestamp(a.finished || a.started))}</time></header>`;
    let body = "";
    if (message && !filter.startsWith("p")) body += `<div class="rs-message"><small>Group chat</small>${esc(message)}</div>`;
    if (note && filter !== "group") body += `<div class="rs-note"><small>Notepad · visible to you and ${label(i)}</small>${esc(note)}</div>`;
    if (!body) {
      const explanation = a.error === "stopped" ? "Stopped before publishing." : a.error || (!a.finished ? (live ? "Taking a turn…" : "Interrupted") :
        message ? "Posted to the group. No note this turn." : "Quiet turn");
      body = `<p class="chat-meta">${esc(explanation)}</p>`;
    }
    const usage = a.finished ? [seconds(a.seconds), a.tokenCounts ? `${a.read} tokens in · ${a.wrote} out` : "Tokens unknown",
      money(a.turnCost, a.estimated) || "Cost unknown"] : [];
    return `<article class="rs-turn">${who}${body}<footer>Round ${esc(a.turn)}${usage.length ? " · " + esc(usage.join(" · ")) : ""}</footer></article>`;
  }).join("");
  const empty = filter === "group" ? "No group messages yet." : "No turns recorded here yet.";
  const complete = run.end?.state === "unverified";
  const unstarted = run.end?.calls === 0 && !run.agents.size;
  const cost = money(run.end?.cost_usd) || (unstarted ? "No agent calls" : "Cost unknown");
  const reason = String(run.end?.reason || "").replace(/^p([1-4])_t([1-8]):\s*/, "Agent $1 · Round $2 · ");
  const detail = complete ? run.end.final : run.end?.paused ? "Resume to continue the same session" :
    run.end?.state === "stopped" ? "Published entries saved" : reason;
  const result = run.end ? `<p>${esc(detail)} · ${esc(cost)}</p>` : "";
  return `<section class="rs-session" aria-label="Research session">
    <div class="rs-overview"><strong>${esc(status)}</strong> · ${complete ? esc(plural(rounds, "round")) : `${finished.length} of ${models.length * rounds} turns`} · ${minutes} min · $${esc(usd)} stop
      <p>Requested · ${models.map((m, i) => `${label(i)} · ${esc(person(m).name)}`).join(" &nbsp; / &nbsp; ")}</p>
      ${result}</div>
    <div class="rs-tabs" role="group" aria-label="Research views">${tabs}</div>
    ${rows || `<p class="chat-meta">${empty}</p>`}
  </section>`;
}
