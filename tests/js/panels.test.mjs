// Tests for Queue, Usage (periods + unknown cost disclosure) and terminal diff commands in Stage.
import assert from "node:assert/strict";
import { test } from "node:test";

import { computeUsage, diffHTML, queueSheetHTML, summarizeQueue, terminalDiffHTML, usageSheetHTML } from "../../src/agent_arena/stage/panels.mjs";

test("queue summary and sheet expose hold, resume, reorder, cancel, open, and clear actions", () => {
  const heldQueue = {
    held: true,
    worker: false,
    items: [
      { id: "q1", mode: "flow", state: "waiting", title: "First build", body: { repo: "/Users/alice/proj", spec: { nodes: [{}, {}] } } },
      { id: "q2", mode: "ask", state: "done", title: "Earlier question", run: "20261215T000000Z-ask-111111", body: { agents: "claude:sonnet" } },
    ],
  };
  const info = summarizeQueue(heldQueue);
  assert.equal(info.held, true);
  assert.equal(info.waiting, 1);
  assert.equal(info.finished, 1);
  assert.equal(info.holdAction, "resume");
  assert.equal(info.holdLabel, "Start queue");

  const html = queueSheetHTML(heldQueue);
  assert.match(html, /data-qact="resume"/);
  assert.match(html, /data-qact="clear"/);
  assert.match(html, /data-do="queue-move" data-id="q1" data-steps="-1"/);
  assert.match(html, /data-do="queue-move" data-id="q1" data-steps="1"/);
  assert.match(html, /data-do="queue-remove" data-id="q1"/);
  assert.match(html, /data-do="queue-open" data-run="20261215T000000Z-ask-111111"/);
  assert.match(html, /~\/proj/);

  const runningQueue = { held: false, worker: true, items: [{ id: "q3", mode: "build", state: "running", title: "Live" }] };
  assert.equal(summarizeQueue(runningQueue).holdAction, "hold");
});

test("usage periods filter accurately and unknown costs are never displayed as zero", () => {
  const now = Date.parse("2026-12-16T12:00:00Z");
  const runs = [
    {
      name: "r-today-unpriced",
      started: "2026-12-16T09:00:00Z",
      calls: 3,
      input_tokens: 12000,
      output_tokens: 800,
      cost_usd: null,
      cost_unknown: true,
      agent_seconds: 18.4,
      usage: [{ provider: "codex_cli", model: "gpt-6.1-sol", calls: 3, input: 12000, output: 800, cost_usd: null, unpriced: 3 }],
    },
    {
      name: "r-week-priced",
      started: "2026-12-12T10:00:00Z",
      calls: 5,
      input_tokens: 45000,
      output_tokens: 2100,
      cost_usd: "0.42",
      cost_unknown: false,
      agent_seconds: 34.1,
      usage: [{ provider: "claude_cli", model: "claude-haiku-5-5", calls: 5, input: 45000, output: 2100, cost_usd: "0.42", unpriced: 0 }],
    },
    {
      name: "r-old",
      started: "2026-10-01T10:00:00Z",
      calls: 2,
      input_tokens: 5000,
      output_tokens: 300,
      cost_usd: "0.10",
      cost_unknown: false,
      agent_seconds: 9.0,
      usage: [{ provider: "claude_cli", model: "claude-sonnet", calls: 2, input: 5000, output: 300, cost_usd: "0.10", unpriced: 0 }],
    },
  ];

  // Today (1 day): only the unpriced Codex run ran -> headline must say "Unknown", never "$0.00"!
  const today = computeUsage(runs, 1, now);
  assert.equal(today.total.runs, 1);
  assert.equal(today.costHeadline, "Unknown");
  assert.match(today.costNote, /1 run with unknown cost not counted/);
  const todayHTML = usageSheetHTML(runs, 1, now);
  assert.match(todayHTML, /<b>Unknown<\/b>/);
  assert.match(todayHTML, /<td class="is-num">unknown<\/td>/);

  // 7 days: priced + unpriced -> shows known total with explicit unknown-run disclosure.
  const week = computeUsage(runs, 7, now);
  assert.equal(week.total.runs, 2);
  assert.equal(week.total.calls, 8);
  assert.equal(week.costHeadline, "≈$0.42");
  assert.match(week.costNote, /1 run with unknown cost not counted/);

  // All time (0): includes October run and switches to multi-day/week buckets cleanly.
  const all = computeUsage(runs, 0, now);
  assert.equal(all.total.runs, 3);
  assert.equal(all.total.calls, 10);
  const allHTML = usageSheetHTML(runs, 0, now);
  assert.match(allHTML, /Model calls per week/);
  assert.match(allHTML, /Show as a table/);
});

test("terminalDiffHTML renders copyable diff and pinned acceptance commands", () => {
  const html = terminalDiffHTML({ look: "git -C '/repo' diff abc..def", accept: "team accept '/run' --revision def" });
  assert.match(html, /The same from a terminal/);
  assert.match(html, /data-do="copy-cmd" data-cmd="git -C &#39;\/repo&#39; diff abc\.\.def"/);
  assert.match(html, /data-do="copy-cmd" data-cmd="team accept &#39;\/run&#39; --revision def"/);
  assert.doesNotMatch(terminalDiffHTML({ look: "git diff", accept: "" }), /Accept/);
});

test("change sheet escapes filenames and code and numbers each side of a patch", () => {
  const html = diffHTML([
    "diff --git a/<file> b/<file>", "--- a/<file>", "+++ b/<file>",
    "@@ -3 +8 @@", "-old", "+<script>", "@@ -11 +16 @@", " context",
  ].join("\n"));
  assert.ok(html.includes("&#60;file&#62;"));
  assert.ok(html.includes("&#60;script&#62;"));
  assert.doesNotMatch(html, /<file>|<script>/);
  assert.match(html, /is-del.*st-ln">3</);
  assert.match(html, /is-add.*st-ln">8</);
  assert.match(html, /st-hunk.*st-ln">16</);
});

test("change sheet distinguishes empty, deleted and truncated patches", () => {
  assert.match(diffHTML(""), /no changes/);
  const html = diffHTML("--- a/old\n+++ /dev/null\n@@ -1,601 +0,0 @@\n" + "-x\n".repeat(600) + "-hidden");
  assert.match(html, /old \(removed\)/);
  assert.match(html, /1 more lines/);
  assert.doesNotMatch(html, /hidden/);
});
