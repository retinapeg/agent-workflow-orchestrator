// Evals are separate from project conversations, usage totals and the build queue.
import { esc, ICON } from "./view.mjs";

const names = { claude: "Claude Code", codex: "Codex", orchestrator: "Orchestrator" };
const arms = Object.keys(names);
const active = (b) => ["starting", "waiting", "running"].includes(b?.state);
const amount = (s) => s == null ? "Unknown" : "$" + Number(s).toFixed(Number(s) > 0 && Number(s) < 0.01 ? 6 : 2);
const count = (n) => n == null ? "Unknown" : n.toLocaleString();
const unit = (n, word) => n + " " + word + (n === 1 ? "" : "s");
const pct = (fraction) => Math.round(100 * fraction) + "%";
const date = (s) => new Date(s * 1000).toLocaleString(undefined,
  { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" });
const rate = (arm) => arm.n ? pct(arm.passed / arm.n) : "—";
const label = (id) => `<span class="ev-key ev-${id}">${names[id]}</span>`;
const billing = (plan) => {
  if (plan.mode !== "live") return "";
  if (!plan.billing) return "Subscription requested (legacy plan)";
  const method = (id) => ({ subscription: "subscription", api: "API credits" })[plan.billing[id]] || "unknown";
  return `Claude Code · ${method("claude")} / Codex · ${method("codex")}`;
};

const fields = {
  tasks: ["Tasks per round", 2, 6], repeats: ["Repeats per task", 1, 10],
  seconds: ["Seconds per trial", 5, 1800], minutes: ["Total minutes", 1, 10080],
  max_calls: ["Dispatch limit", 5, 500], usd: ["Simulated USD limit", 0.01, 9999],
  idle_seconds: ["Idle seconds", 10, 3600], delay_minutes: ["Delay in minutes", 0, 10079],
  rounds: ["Rounds", 1, 10], interval_minutes: ["Minutes apart", 0, 1440],
};
const field = (key, value) => {
  const [name, min, max] = fields[key];
  return `<label>${name}<input type="number" required name="${key}" value="${esc(value)}" min="${min}" max="${max}" step="${key === "usd" ? "0.0001" : "1"}"></label>`;
};

function setup(data) {
  const input = (key) => field(key, data.defaults[key]);
  return `<form class="ev-create">
    <h4>New offline comparison</h4>
    <p>Each task starts from the same commit in three fresh workspaces. Every round includes the synthetic LeoOS incident and rotates the remaining tasks. Private tests run separately.</p>
    <div class="ev-participants">${arms.map(label).join("")} <span>Gemini · future adapter</span></div>
    <div class="ev-fields">${["tasks", "repeats", "seconds", "minutes", "max_calls", "usd"].map(input).join("")}</div>
    <label class="ev-schedule"><input type="checkbox" name="schedule"> Schedule for an idle Mac</label>
    <fieldset class="ev-fields" hidden disabled>
      ${field("idle_seconds", 60)}${input("delay_minutes")}${input("rounds")}${field("interval_minutes", 5)}
    </fieldset>
    <div class="ev-preview"></div>
    <p>One standalone session per agent. Stage can dispatch a builder, one repair and a reviewer within the same trial time and cost limits. The wall clock includes waiting.</p>
    <div class="ev-actions">${data.batch ? '<button class="st-btn" type="button" data-ev="cancel">Cancel</button>' : ""}
      <button class="st-btn is-main" type="submit" ${data.busy ? "disabled" : ""}>Run offline</button></div>
    </form>`;
}

export function comparison(stats) {
  if (!stats.n) return `<div class="ev-missing">${active(stats) ?
    "Scores appear after all three participants finish the same task." :
    "No complete groups to compare. Any attempted trials are listed below."}</div>`;
  return `<div class="ev-table"><table><thead><tr><th>Participant</th><th>Passed · 95% CI</th>
    <th>Median</th><th>Tokens</th><th>USD</th><th>Regression</th><th>Scope</th><th>Recovered</th></tr></thead>
    <tbody>${arms.map((id) => {
      const a = stats.arms[id];
      const cost = a.dispatches ? amount(a.usd) : "—";
      const tokens = a.input == null || a.output == null ? null : a.input + a.output;
      return `<tr><th>${label(id)}</th><td data-col="Passed · 95% CI"><b>${rate(a)}</b> ${a.passed}/${a.n}
        <small>${a.interval ? a.interval.map(pct).join(" – ") : "No match yet"}</small></td>
        <td data-col="Median">${a.median_seconds == null ? "—" : a.median_seconds.toFixed(2) + "s"}</td>
        <td data-col="Tokens">${a.dispatches ? count(tokens) : "—"}</td><td data-col="USD">${cost}</td>
        <td data-col="Regressions">${a.regressions}</td><td data-col="Scope">${a.scope}</td><td data-col="Recovered">${a.recoveries ? `${a.recovered}/${a.recoveries}` : "—"}</td></tr>`;
    }).join("")}</tbody></table></div>
    <p>Only complete groups of three count. Wilson 95% intervals describe these trials. Repeated tasks can be correlated. Recovery counts successful repairs or resumes.</p>`;
}

function trends(data) {
  if (!data.history.length) return "";
  return `<details data-part="history" open><summary>History &amp; trends <small>Newest first · pass rate by batch</small></summary>
    <div class="ev-history">${data.history.map((s) => `<button data-ev="select" data-key="${esc(s.id)}" aria-pressed="${s.id === data.batch?.plan.id}">
      <span>${date(s.created)}<small>${esc(s.commit)} · ${esc(s.state)} · n=${s.n}</small></span>
      ${arms.map((id) => {
        const a = s.arms[id];
        const width = a.n ? rate(a) : "0%";
        return `<span class="ev-bar ev-${id}" title="${names[id]} · ${a.passed}/${a.n}">${rate(a)}<i style="width:${width}"></i></span>`;
      }).join("")}</button>`).join("")}</div>
    <p>${arms.map(label).join(" ")} · Panels and versions may differ. Read each batch separately.</p>
    </details>`;
}

function trialHTML(row, plan, i) {
  const task = plan.panel.find((p) => p.key === row.task && p.round === row.round);
  const problems = [
    ["Outside scope", row.scope], ["Missed", row.failed_targets], ["Regression", row.regressions],
    ["New test failures", row.new_failures], ["Baseline", row.prior_failures], ["Changed", row.changed],
  ].filter(([, values]) => values?.length);
  const outcome = row.safe_hold ? "Safe hold" : row.preserved_baseline ? "Baseline preserved" : row.status;
  const correct = row.targets ? `${row.targets - row.failed_targets.length}/${row.targets} targets · ${row.controls - row.regressions.length}/${row.controls} controls · Public ${esc(row.public)}` : "";
  return `<details class="ev-row" data-part="trial-${i}">
    <summary>${label(row.arm)} <span>${esc(task?.title || row.task)} <small>R${row.round + 1} · repeat ${row.repeat + 1}</small></span>
      <b class="${row.passed ? "ev-pass" : ""}">${esc(outcome)}</b></summary>
    <div>${correct ? `<strong>${correct}</strong>` : ""}
    ${row.reason ? `<p>${esc(row.reason)}</p>` : ""}
    ${row.public_blocked ? `<p>${esc(row.public_blocked)}</p>` : ""}
    ${problems.map(([key, values]) => `<p><b>${key}</b> · ${esc(values.join(", "))}</p>`).join("")}
    <p>${row.seconds == null ? "Time pending" : row.seconds.toFixed(3) + "s"} · ${unit(row.repairs || 0, "repair")} · ${unit(row.resumes || 0, "resume")} · ${unit(row.interventions, "human stop")} · ${esc(row.native || row.status)}</p>
    <p>Start <code>${esc(task?.base.slice(0, 12))}</code> ${row.candidate ? `→ <code>${esc(row.candidate.slice(0, 12))}</code>` : ""}</p>
    ${row.dispatches.map((c) => `<p>${esc(c.model)} · ${esc(c.effort)} · ${esc(c.access)} · ${c.pending ? "Pending charge" :
      `${count(c.input)} in / ${count(c.output)} out · ${amount(c.usd)} · reported ${esc(c.reported_models.join(", ") || "unknown")}`}</p>`).join("")}</div></details>`;
}

function results(batch) {
  const { stats: s, plan: p, trials } = batch;
  const current = trials.at(-1);
  const doing = active(batch) && current?.status === "running" ?
    ` · ${names[current.arm]} / ${esc(current.task)}` : "";
  return `<article>
    <div class="ev-title"><div><h4>${esc(s.state)} · ${s.completed} of ${p.size} trials</h4>
      <p>${date(p.created)} · ${esc(s.commit)}${p.harness.dirty ? " (modified)" : ""} · ${p.tasks} tasks × ${unit(p.repeats, "repeat")} × ${unit(p.rounds, "round")}${doing}</p></div>
      ${active(batch) ? `<button data-ev="stop" class="st-btn" ${batch.stopping ? "disabled" : ""}>${ICON.stop} ${batch.stopping ? "Stopping…" : "Stop"}</button>` : ""}
    </div>
    ${active(batch) ? `<progress max="${p.size}" value="${s.completed}"></progress>` : ""}
    ${s.reason ? `<p class="ev-alert">${esc(s.reason)}</p>` : ""}
    ${p.mode === "live" ? `<p>${esc(billing(p))}</p>` : ""}
    <p>${s.usage.dispatches}/${p.max_calls} dispatches · ${amount(s.usage.usd)} / $${esc(p.usd)}${s.usage.unpriced ? ` · ${s.usage.unpriced} unsettled` : ""} · ${unit(s.environment, "environment failure")} · ${unit(s.interventions, "human stop")}</p>
    ${comparison(s)}
    ${s.n ? `<p>The synthetic LeoOS task rewards a correct import with the existing planner failure preserved. A safe hold means Stage blocked delivery. No code is accepted.</p>` : ""}
    <details data-part="protocol"><summary>Protocol &amp; limits</summary><div class="ev-meta">
      <p>${esc(p.models.claude)} · ${esc(p.models.codex)} · ${esc(p.effort)} effort · Gemini is a future adapter.</p>
      <p>${p.seconds}s and $${esc(p.per_trial_usd)} each · ${p.minutes} min total · ${p.idle_seconds ? `${p.idle_seconds}s idle · ${p.delay_minutes} min delay · ${p.interval_minutes} min apart` : "Immediate"}</p>
      <p>Suite ${esc(p.harness.suite)} · Python ${esc(p.harness.python)} · Source <code>${esc(s.version.slice(0, 12))}</code></p>
      ${s.n ? `<p>All target checks passed · ${arms.map((id) => names[id] + " " + s.arms[id].correct + "/" + s.n).join(" · ")}</p>` : ""}
      ${p.panel.map((t, i) => `<details data-part="task-${i}"><summary>${esc(t.category)} · ${esc(t.title)} <small>Round ${t.round + 1}</small></summary>
        <p>Starting commit <code>${esc(t.base)}</code> · seed ${t.seed}</p><p class="ev-task">${esc(t.prompt)}</p></details>`).join("")}
    </div></details>
    ${trials.length ? `<details data-part="trials"><summary>Trial evidence <small>${trials.length} started</small></summary>
      ${trials.map((r, i) => trialHTML(r, p, i)).join("")}</details>` : ""}
  </article>`;
}

export function panelHTML(data, editing = false) {
  const offline = data.mode === "offline";
  const form = offline && (editing || !data.batch);
  return `<div class="ev-title">
      <div class="ev-switch" role="group" aria-label="Evaluation mode">
        <button data-ev="offline" aria-pressed="${offline}">Offline</button>
        <button data-ev="live" aria-pressed="${!offline}">Live</button>
      </div>
      ${offline && !form ? `<button data-ev="new" class="st-btn" ${data.busy ? "disabled" : ""}>${ICON.plus}New comparison</button>` : ""}
    </div>
    <div class="ev-notice">${offline
      ? "Offline simulation · Scripted agents test the harness. Usage and costs are simulated. No provider calls."
      : "Subscription or API credits · Live starts require a billing choice for each client and an explicit, one-use CLI approval."}</div>
    <div class="ev-errors" role="alert"></div>
    ${data.invalid ? `<p class="ev-alert">${data.invalid} unreadable records excluded.</p>` : ""}
    ${data.busy && !active(data.batch) ? '<p>An evaluation is running. Open its batch to stop it.</p>' : ""}
    ${form ? setup(data) : data.batch ? results(data.batch) : `<div class="ev-empty">${ICON.flask}<h4>No live results yet</h4>
      <p>Check sign-ins with <code>team eval preflight --billing subscription</code>. After an offline comparison, preview a bounded trial with <code>team eval plan-live</code>. The preview makes no provider calls.</p>
      <p>Claude Code · Codex · Orchestrator · Gemini (future adapter)</p></div>`}
    ${form ? "" : trends(data)}`;
}

export function mountEvals(host, api) {
  let data, timer, sequence = 0, editing = false, posting = false;
  const err = (error) => { (host.querySelector(".ev-errors") || host).textContent = error.message; };
  const preview = () => {
    const form = host.querySelector("form");
    if (!form) return;
    const f = form.elements;
    const scheduled = f.schedule.checked;
    const block = form.querySelector("fieldset");
    block.hidden = block.disabled = !scheduled;
    const groups = Number(f.tasks.value) * Number(f.repeats.value) * (scheduled ? Number(f.rounds.value) : 1);
    form.querySelector(".ev-preview").textContent = `${groups * 3} trials · Up to ${groups * 5} dispatches for full coverage` +
      (Number(f.max_calls.value) < groups * 5 ? ". Your limit may stop the batch early." : "");
    form.querySelector("[type=submit]").textContent = scheduled ? "Schedule offline" : "Run offline";
  };
  const render = (keep = false) => {
    const closed = new Map([...host.querySelectorAll("details")].map((x) => [x.dataset.part, x.open]));
    const focus = host.contains(document.activeElement) ? document.activeElement.dataset.ev : "";
    const scroll = host.parentElement.scrollTop;
    host.innerHTML = panelHTML(data, editing);
    preview();
    if (keep) {
      for (const d of host.querySelectorAll("details")) if (closed.has(d.dataset.part)) d.open = closed.get(d.dataset.part);
      if (focus) host.querySelector(`[data-ev="${focus}"]`)?.focus({ preventScroll: true });
    }
    host.parentElement.scrollTop = keep ? scroll : 0;
  };
  const load = async (mode = "offline", key = "", keep = false) => {
    clearTimeout(timer);
    const id = ++sequence;
    try {
      const next = await api(`/api/evals?mode=${mode}&id=${encodeURIComponent(key)}`);
      if (!host.isConnected || id !== sequence) return;
      data = next;
      editing = false;
      render(keep);
      if (data.busy && !host.querySelector("form")) timer = setTimeout(() => {
        if (host.isConnected && !posting && !editing) load(mode, key, true);
      }, 1200);
    } catch (error) {
      if (id === sequence) err(error);
    }
  };
  async function post(body) {
    if (posting) return;
    posting = true;
    clearTimeout(timer);
    ++sequence;
    const button = host.querySelector("[type=submit], [data-ev=stop]");
    button.disabled = true;
    try {
      const r = await api("/api/evals", body);
      await load(data.mode, r.id || data.batch?.plan.id);
    } catch (error) {
      err(error);
      button.disabled = false;
    } finally {
      posting = false;
    }
  }
  host.addEventListener("input", preview);
  host.addEventListener("submit", (e) => {
    e.preventDefault();
    const options = { ...data.defaults };
    for (const [key, value] of new FormData(e.target)) {
      if (key in fields) options[key] = key === "usd" ? value : Number(value);
    }
    post({ action: "offline", options });
  });
  host.addEventListener("click", (e) => {
    const button = e.target.closest("[data-ev]");
    if (!button || posting) return;
    const action = button.dataset.ev;
    if (action === "new" || action === "cancel") {
      ++sequence;
      editing = action === "new";
      render();
    } else if (action === "select") load(data.mode, button.dataset.key);
    else if (action === "stop") post({ action: "stop", mode: data.mode, id: data.batch.plan.id });
    else load(action);
  });
  host.textContent = "Reading local evaluations…";
  load();
}
