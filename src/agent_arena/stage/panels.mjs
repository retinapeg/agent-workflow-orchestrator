// Queue, Usage & terminal diff helpers ported from the retired watch.html into Stage.
// Pure rendering and aggregation functions so Node tests and Stage share one implementation.

import { plural, seconds } from "./people.mjs";
import { esc } from "./view.mjs";

const DAY_MS = 86_400_000;
const KIND_LABEL = { swarm: "Swarm", ask: "Answer", build: "Build", flow: "Workflow" };

export const homePath = (value) => String(value || "").replace(/^\/Users\/[^/]+/, "~");

export function compactCount(value) {
  const n = Number(value) || 0;
  if (n >= 1e9) return `${(n / 1e9).toFixed(1)}B`;
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)}M`;
  if (n >= 1e4) return `${(n / 1e3).toFixed(1)}K`;
  return Math.round(n).toLocaleString("en-US");
}

export function usdText(value) {
  return `$${(Number(value) || 0).toFixed(2)}`;
}

// ---------------------------------------------------------------- Queue

export function summarizeQueue(queue) {
  const safe = queue && typeof queue === "object" ? queue : {};
  const items = Array.isArray(safe.items) ? safe.items : [];
  const held = Boolean(safe.held);
  const worker = Boolean(safe.worker);
  const waiting = items.filter((item) => item.state === "waiting").length;
  const running = items.filter((item) => item.state === "running").length;
  const finished = items.filter((item) => !["waiting", "running"].includes(item.state)).length;
  const active = waiting + running;
  const stalled = waiting > 0 && running === 0 && !worker && !held;
  const status = held
    ? "On hold: nothing new will start."
    : running > 0
      ? `Running ${running} · ${waiting} waiting`
      : stalled
        ? "Not running."
        : waiting > 0
          ? "Starting…"
          : "Queue is idle.";
  return {
    held,
    worker,
    items,
    waiting,
    running,
    finished,
    active,
    stalled,
    status,
    holdAction: held || stalled ? "resume" : "hold",
    holdLabel: held || stalled ? "Start queue" : "Hold queue",
  };
}

export function queueSheetHTML(queue) {
  const info = summarizeQueue(queue);
  const controls = [];
  if (info.finished > 0) {
    controls.push('<button class="st-btn" type="button" data-do="queue-act" data-qact="clear">Clear finished</button>');
  }
  if (info.items.length > 0 || info.held) {
    controls.push(
      `<button class="st-btn${info.holdAction === "resume" ? " is-main" : ""}" type="button" data-do="queue-act" data-qact="${info.holdAction}">${esc(info.holdLabel)}</button>`,
    );
  }
  const lead = `<p class="st-icap" style="margin-bottom:10px">Work added with <b>Queue</b> runs one after another, top first. Stopping an active run holds the queue. Keep this Mac awake and powered while queued work runs.</p>
    <div class="st-qbar"><span class="st-dim">${esc(info.status)}</span><span class="st-gap"></span>${controls.join("")}</div>`;

  if (!info.items.length) {
    return `${lead}<div class="st-empty">Nothing is queued. Prepare a proposal on stage and press Queue to line it up.</div>`;
  }

  const rows = info.items
    .map((item) => {
      const asked = item.body || {};
      const spec = asked.spec || {};
      const targetRepo = homePath(asked.repo || spec.repo || "");
      const who =
        asked.agents ||
        (Array.isArray(asked.models) ? asked.models.join(", ") : "") ||
        asked.agent ||
        (Array.isArray(spec.nodes) ? `${plural(spec.nodes.length, "step")}` : "");
      const meta = [KIND_LABEL[item.mode] || item.mode, targetRepo, who, item.note].filter(Boolean).join(" · ");
      const stateWord = item.state === "done" ? (item.mode === "build" || item.mode === "flow" ? "passed" : "finished") : item.state;
      const stateTone = item.state === "done" ? "st-good" : ["failed", "interrupted"].includes(item.state) ? "st-bad" : "st-dim";
      const btns = [];
      if (item.run) {
        btns.push(`<button class="st-btn" type="button" data-do="queue-open" data-run="${esc(item.run)}">Open</button>`);
      }
      if (item.state === "waiting") {
        btns.push(
          `<button class="st-btn" type="button" data-do="queue-move" data-id="${esc(item.id)}" data-steps="-1" aria-label="Move earlier" title="Move earlier">↑</button>`,
          `<button class="st-btn" type="button" data-do="queue-move" data-id="${esc(item.id)}" data-steps="1" aria-label="Move later" title="Move later">↓</button>`,
          `<button class="st-btn is-stop" type="button" data-do="queue-remove" data-id="${esc(item.id)}">Remove</button>`,
        );
      }
      return `<div class="st-qrow" data-qid="${esc(item.id)}" data-qstate="${esc(item.state)}">
        <div class="st-qmain"><b>${esc(item.title || "(no text)")}</b><small>${esc(meta)}</small></div>
        <div class="st-qacts"><span class="${stateTone}">${esc(stateWord)}</span>${btns.join("")}</div>
      </div>`;
    })
    .join("");

  return `${lead}<div class="st-qlist">${rows}</div>`;
}

// ---------------------------------------------------------------- Usage

const dayStart = (ms) => {
  const d = new Date(ms);
  d.setHours(0, 0, 0, 0);
  return d.getTime();
};
const addDays = (ms, count) => {
  const d = new Date(ms);
  return new Date(d.getFullYear(), d.getMonth(), d.getDate() + count).getTime();
};
const daysBetween = (from, to) => Math.round((to - from) / DAY_MS);
const dayLabel = (ms, long = false) =>
  new Date(ms).toLocaleDateString(
    "en-US",
    long ? { weekday: "short", day: "numeric", month: "short", year: "numeric" } : { day: "numeric", month: "short" },
  );

function niceMax(value) {
  if (!(value > 0)) return 1;
  const power = 10 ** Math.floor(Math.log10(value));
  const lead = value / power;
  return (lead <= 1 ? 1 : lead <= 2 ? 2 : lead <= 5 ? 5 : 10) * power;
}

export function computeUsage(runs, days = 30, nowMs = Date.now()) {
  const list = Array.isArray(runs) ? runs : [];
  const numDays = Number(days) || 0;
  const today = dayStart(nowMs);
  const since = numDays > 0 ? addDays(today, 1 - numDays) : 0;
  const rows = list.filter((r) => r && r.started && Date.parse(r.started) >= since);

  const total = { runs: rows.length, calls: 0, input: 0, output: 0, cost: 0, priced: 0, unknown: 0, seconds: 0 };
  const byModelMap = new Map();

  for (const r of rows) {
    total.calls += Number(r.calls) || 0;
    total.input += Number(r.input_tokens) || 0;
    total.output += Number(r.output_tokens) || 0;
    total.seconds += Number(r.agent_seconds) || 0;
    if (r.cost_usd !== null && r.cost_usd !== undefined) {
      total.cost += Number(r.cost_usd) || 0;
      total.priced += 1;
    }
    if (r.cost_unknown) total.unknown += 1;
    for (const u of Array.isArray(r.usage) ? r.usage : []) {
      const key = `${u.provider || ""} ${u.model || ""}`;
      const m = byModelMap.get(key) || {
        provider: String(u.provider || ""),
        model: String(u.model || ""),
        calls: 0,
        input: 0,
        output: 0,
        cost: 0,
        priced: 0,
        unpriced: 0,
      };
      m.calls += Number(u.calls) || 0;
      m.input += Number(u.input) || 0;
      m.output += Number(u.output) || 0;
      m.unpriced += Number(u.unpriced) || 0;
      if (u.cost_usd !== null && u.cost_usd !== undefined) {
        m.cost += Number(u.cost_usd) || 0;
        m.priced += 1;
      }
      byModelMap.set(key, m);
    }
  }

  let unit = "day";
  const points = [];
  if (rows.length) {
    const first = numDays > 0 ? since : dayStart(Math.min(...rows.map((r) => Date.parse(r.started))));
    const span = Math.max(1, daysBetween(first, today) + 1);
    const step = span <= 45 ? 1 : span <= 320 ? 7 : 30;
    unit = step === 1 ? "day" : step === 7 ? "week" : "30 days";
    for (let day = 0; day < span; day += step) {
      const start = addDays(first, day);
      points.push({
        start,
        label: dayLabel(start, false),
        long: step === 1 ? dayLabel(start, true) : `${unit === "week" ? "Week" : "30 days"} from ${dayLabel(start, true)}`,
        calls: 0,
        cost: 0,
        unknown: 0,
      });
    }
    for (const r of rows) {
      const idx = Math.min(points.length - 1, Math.max(0, Math.floor(daysBetween(first, dayStart(Date.parse(r.started))) / step)));
      points[idx].calls += Number(r.calls) || 0;
      if (r.cost_usd !== null && r.cost_usd !== undefined) points[idx].cost += Number(r.cost_usd) || 0;
      if (r.cost_unknown) points[idx].unknown += 1;
    }
  }

  const byModel = [...byModelMap.values()].sort((a, b) => b.calls - a.calls);
  // Never advertise unknown cost as $0!
  const costHeadline = total.priced > 0 ? `≈${usdText(total.cost)}` : total.unknown > 0 ? "Unknown" : "—";
  const costNote = total.unknown > 0
    ? `${plural(total.unknown, "run")} with unknown cost not counted`
    : "at API list prices";

  return { total, costHeadline, costNote, unit, points, byModel, totalRunsAllTime: list.length };
}

function columnChartHTML(title, subtitle, points, format, whole = false) {
  const W = 520;
  const H = 176;
  const left = 48;
  const right = 12;
  const top = 20;
  const bottom = 24;
  const max = niceMax(Math.max(0, ...points.map((p) => p.value)));
  const plotH = H - top - bottom;
  const band = (W - left - right) / Math.max(1, points.length);
  const thick = Math.max(2, Math.min(24, band - 2));
  const y = (v) => top + plotH - (v / max) * plotH;

  const gridLines = [];
  for (const fraction of whole && max % 2 ? [1] : [0.5, 1]) {
    const yPos = y(max * fraction).toFixed(1);
    gridLines.push(
      `<line class="st-ch-grid" x1="${left}" x2="${W - right}" y1="${yPos}" y2="${yPos}"/>`,
      `<text class="st-ch-tick" x="${left - 6}" y="${(Number(yPos) + 4).toFixed(1)}" text-anchor="end">${esc(format(max * fraction))}</text>`,
    );
  }
  gridLines.push(`<text class="st-ch-tick" x="${left - 6}" y="${(y(0) + 4).toFixed(1)}" text-anchor="end">${esc(format(0))}</text>`);

  const tallest = points.reduce((best, p, i) => (p.value > (points[best]?.value ?? 0) ? i : best), -1);
  const bars = points
    .map((pt, i) => {
      const x = left + i * band + (band - thick) / 2;
      const h = (pt.value / max) * plotH;
      let col = "";
      if (h > 0) {
        const r = Math.min(4, thick / 2, h);
        const yTop = y(pt.value);
        const yBase = y(0);
        col = `<path class="st-ch-col" d="M${x.toFixed(1)},${yBase.toFixed(1)} V${(yTop + r).toFixed(1)} Q${x.toFixed(1)},${yTop.toFixed(1)} ${(x + r).toFixed(1)},${yTop.toFixed(1)} H${(x + thick - r).toFixed(1)} Q${(x + thick).toFixed(1)},${yTop.toFixed(1)} ${(x + thick).toFixed(1)},${(yTop + r).toFixed(1)} V${yBase.toFixed(1)} Z"><title>${esc(`${pt.long}: ${format(pt.value)}`)}</title></path>`;
      }
      const topLabel =
        i === tallest && pt.value > 0
          ? `<text class="st-ch-val" x="${Math.max(left + 18, Math.min(W - right - 18, x + thick / 2)).toFixed(1)}" y="${(y(pt.value) - 5).toFixed(1)}" text-anchor="middle">${esc(format(pt.value))}</text>`
          : "";
      return col + topLabel;
    })
    .join("");

  const marks = points.length < 3 ? points.map((_, i) => i) : [0, Math.floor((points.length - 1) / 2), points.length - 1];
  const xLabels = [...new Set(marks)]
    .map((i) => {
      const anchor = i === 0 ? "start" : i === points.length - 1 ? "end" : "middle";
      const x = i === 0 ? left : i === points.length - 1 ? W - right : left + i * band + band / 2;
      return `<text class="st-ch-tick" x="${x.toFixed(1)}" y="${H - 6}" text-anchor="${anchor}">${esc(points[i].label)}</text>`;
    })
    .join("");

  const nonZero = points.filter((p) => p.value > 0);
  const tableHTML = nonZero.length
    ? `<table class="st-utable"><tbody>${nonZero.map((p) => `<tr><td>${esc(p.long)}</td><td class="is-num">${esc(format(p.value))}</td></tr>`).join("")}</tbody></table>`
    : '<p class="st-icap">Nothing in this period.</p>';

  return `<div class="st-ucard">
    <b>${esc(title)}</b>
    <small class="st-dim">${esc(subtitle)}</small>
    <svg class="st-uchart" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(`${title}. ${subtitle}`)}">
      ${gridLines.join("")}
      ${bars}
      <line class="st-ch-axis" x1="${left}" x2="${W - right}" y1="${y(0).toFixed(1)}" y2="${y(0).toFixed(1)}"/>
      ${xLabels}
    </svg>
    <details class="st-raw"><summary>Show as a table</summary>${tableHTML}</details>
  </div>`;
}

export function usageSheetHTML(runs, days = 30, nowMs = Date.now()) {
  const numDays = Number(days) || 0;
  const periods = [
    [1, "Today"],
    [7, "7 days"],
    [30, "30 days"],
    [0, "All"],
  ];
  const tabs = `<div class="st-seg" role="group" aria-label="Usage period" style="max-width:340px;margin-bottom:14px">${periods
    .map(([d, label]) => `<button type="button" class="${numDays === d ? "is-on" : ""}" data-do="usage-days" data-days="${d}">${esc(label)}</button>`)
    .join("")}</div>`;

  const usage = computeUsage(runs, numDays, nowMs);
  if (!usage.total.runs) {
    const emptyMsg = usage.totalRunsAllTime
      ? "Nothing ran in this period. Try a longer period."
      : "Nothing has run yet, so no model calls or tokens have been recorded.";
    return `${tabs}<div class="st-empty">${esc(emptyMsg)}</div>`;
  }

  const { total, costHeadline, costNote, unit, points, byModel } = usage;
  const tiles = [
    ["Runs", String(total.runs), ""],
    ["Model calls", compactCount(total.calls), ""],
    ["Tokens read", compactCount(total.input), "including cached context"],
    ["Tokens written", compactCount(total.output), ""],
    ["Estimated cost", costHeadline, costNote],
    ["Agent time", seconds(total.seconds) || "0s", "summed across agents"],
  ]
    .map(
      ([k, v, n]) =>
        `<div class="st-utile"><span class="st-dim">${esc(k)}</span><b>${esc(v)}</b>${n ? `<small>${esc(n)}</small>` : ""}</div>`,
    )
    .join("");

  const callsChart = columnChartHTML(
    `Model calls per ${unit}`,
    "How much the agents were asked to do",
    points.map((p) => ({ label: p.label, long: p.long, value: p.calls })),
    (v) => compactCount(v),
    true,
  );
  const costChart = columnChartHTML(
    `Estimated cost per ${unit}`,
    total.unknown > 0 ? `Known API-price estimates (${plural(total.unknown, "unpriced run")} excluded)` : "API list-price equivalent",
    points.map((p) => ({ label: p.label, long: p.long, value: p.cost })),
    (v) => usdText(v),
    false,
  );

  const modelRows = byModel
    .map((m) => {
      const through = m.provider.replace("_cli", " CLI").replace("_api", " API");
      const costCell =
        m.priced > 0
          ? `≈${usdText(m.cost)}${m.unpriced ? " + unknown" : ""}`
          : m.unpriced
            ? "unknown"
            : "—";
      return `<tr>
        <td>${esc(m.model || "(not reported)")}</td>
        <td>${esc(through)}</td>
        <td class="is-num">${esc(m.calls.toLocaleString("en-US"))}</td>
        <td class="is-num">${esc(m.input.toLocaleString("en-US"))}</td>
        <td class="is-num">${esc(m.output.toLocaleString("en-US"))}</td>
        <td class="is-num">${esc(costCell)}</td>
      </tr>`;
    })
    .join("");

  const byModelCard = `<div class="st-ucard" style="margin-top:12px">
    <b>By model</b>
    <small class="st-dim">Subscription tools (Claude Code, Codex) use your plan allowance; estimates show API list-price equivalents where pricing is known.</small>
    <table class="st-utable">
      <thead><tr><th>Model</th><th>Through</th><th class="is-num">Calls</th><th class="is-num">Tokens read</th><th class="is-num">Tokens written</th><th class="is-num">Estimated cost</th></tr></thead>
      <tbody>${modelRows}</tbody>
    </table>
  </div>`;

  return `${tabs}<div class="st-utiles">${tiles}</div><div class="st-ucharts">${callsChart}${costChart}</div>${byModelCard}`;
}

// ---------------------------------------------------------------- Terminal diff commands

export function terminalDiffHTML(data) {
  if (!data || (!data.look && !data.accept)) return "";
  const row = (label, cmd) =>
    cmd
      ? `<div class="st-cmdrow"><span class="st-dim">${esc(label)}</span><code>${esc(cmd)}</code><button class="st-btn" type="button" data-do="copy-cmd" data-cmd="${esc(cmd)}">Copy</button></div>`
      : "";
  return `<details class="st-raw st-term-cmds"><summary>The same from a terminal</summary>${row("Look", data.look)}${row("Accept", data.accept)}</details>`;
}

export function diffHTML(patch) {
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
