import assert from "node:assert/strict";
import { test } from "node:test";
import { recordAgentEvent, renderAgentLogs } from "../../src/agent_arena/stage/agent-log.mjs";

const first = "b1.build-1", second = "b2.build-1";
const start = (agent, options = {}) => ({
  kind: "agent_started", agent, step: "build", lane: agent.split(".")[0],
  visit: 1, provider: "codex", model: "gpt-6.3-astra", time: "2026-05-17T12:34:56Z", ...options,
});
const note = options => ({ agent: "run", kind: "note", ...options });
function fold(...events) {
  const logs = new Map();
  for (const e of events) recordAgentEvent(logs, e);
  return logs;
}

test("identical models have separate tabs, actions and responses live and on replay", () => {
  const events = [start(first), start(second), { agent: second, kind: "tool", name: "Edit" }];
  const logs = fold(...events);
  assert.deepEqual([...logs.keys()], [first, second]);
  assert.doesNotMatch(renderAgentLogs(logs), /Editing/);
  const live = renderAgentLogs(logs, second);
  assert.match(live, /data-log-agent="b2.build-1"\s+aria-pressed="true">Builder 2/);
  assert.match(live, /12:34:56/);
  assert.match(live, /Editing a file/);
  assert.match(live, /Requested GPT-6.3 Astra/);
  assert.doesNotMatch(live, /Reported/);
  const end = { agent: second, kind: "agent_finished", ok: true, text: "Implemented.",
    duration_seconds: 62, cost_usd: "0.02", cost_source: "table", calls: [
      { model_source: "reported", model: "gpt-actual", input: 4, cache_read: 5, output: 2 },
      { model_source: "reported", model: "gpt-actual", input: 6, cache_read: 3,
        input_includes_cache_read: true, output: 6 },
    ] };
  recordAgentEvent(logs, end);
  const finished = renderAgentLogs(logs, second);
  assert.match(finished, /1 min 2 s · Reported gpt-actual · 15 tokens in · 8 tokens out · about \$0.02/);
  assert.match(finished, /Implemented\./);
  assert.equal(finished, renderAgentLogs(fold(...events, end), second));
  assert.doesNotMatch(renderAgentLogs(logs, "missing"), /Implemented/);
});

test("delivery and actual retrieval are distinct, even when a note precedes its recipient", () => {
  const mail = { sender: "b1", recipient: "b2", message_id: 7 };
  const logs = fold(start(first), note({ ...mail, what: "team_message",
    message: "Builder 1 to Builder 2 · Agree on <x>." }), start(second));
  assert.match(renderAgentLogs(logs, first), /Sent note #7 to Builder 2/);
  assert.match(renderAgentLogs(logs, second), /Note #7 from Builder 1/);
  assert.doesNotMatch(renderAgentLogs(logs, first), /retrieved/);
  recordAgentEvent(logs, note({ ...mail, what: "team_read" }));
  assert.match(renderAgentLogs(logs, first), /Builder 2 retrieved note #7/);
  assert.match(renderAgentLogs(logs, second), /Retrieved note #7 from Builder 1/);
  recordAgentEvent(logs, note({ what: "team_message", message: "Builder 2 to Builder 1 · Agreed." }));
  for (const id of [first, second]) {
    const html = renderAgentLogs(logs, id);
    assert.match(html, /Agree on &#60;x&#62;\./);
    assert.match(html, /Agreed\./);
  }
});

test("early mail belongs to the real custom step and out-of-scope files are flagged", () => {
  const id = "b2.implement-1";
  const logs = fold(start(first), note({what:"team_message",sender:"b1",recipient:"b2",message_id:1,
    message:"Builder 1 to Builder 2 · contract ready"}),
    start(id,{step:"implement",access:"write"}),
    note({what:"scope",lane:"b2",step:"implement",paths:["ok.py","other.py"],outside:["other.py"]}));
  const html = renderAgentLogs(logs, id);
  assert.match(html, /contract ready.*Edited outside the assignment.*other\.py/s);
  assert.doesNotMatch(html, /ok\.py/);
  assert.equal(logs.size, 2);
});

test("operator receipts go to their own step and visit and builder summaries stay out", () => {
  const inbox = { seat: "b1", step: "review", visit: 1, re: "m" };
  const review = "b1.review-1";
  const logs = fold(start(first), note({ ...inbox, state: "received", message: "Confirm this" }),
    start(review, { step: "review" }), note({ ...inbox, state: "answered", raw: '{"reply":"Confirmed"}', message: "Confirmed" }),
    note({ ...inbox, state: "answered", step: "build", evidence: { type: "build" }, message: "Generic" }),
    note({ ...inbox, state: "answered", step: "build", evidence: { type: "build" },
      raw: '{"reply":"On it","hidden":"PRIVATE"}', message: "On it" }),
    note({ what: "scope", lane: "b1", step: "build", paths: ["a", "b"], revision: "abcdef1234" }),
    start("b1.build-2", { visit: 2 }));
  assert.match(renderAgentLogs(logs, review), /Received your note.*Confirm this.*Replied to your note.*Confirmed/s);
  assert.doesNotMatch(renderAgentLogs(logs, review), /On it|files changed/);
  assert.match(renderAgentLogs(logs, first), /On it[\s\S]*2 files changed/);
  assert.doesNotMatch(renderAgentLogs(logs, first), /Confirm|Generic/);
  assert.doesNotMatch(renderAgentLogs(logs, "b1.build-2"), /On it|Confirm|files changed/);
  assert.doesNotMatch(JSON.stringify([...logs]), /PRIVATE/);
});

test("after a failed merge, scope warnings stay with the builder who overstepped", () => {
  const change = { lane: "b1", step: "build", visit: 1, paths: ["<private>.py"] };
  const logs = fold(start(first), start(second), note({ ...change, what: "scope", revision: "123456789a" }),
    note({ ...change, warning: "undeclared" }));
  const html = renderAgentLogs(logs, first);
  assert.match(html, /1 file changed.*12345678.*Edited outside the assignment.*&#60;private&#62;.py/s);
  assert.doesNotMatch(renderAgentLogs(logs, second), /outside the assignment|private/);
});

test("only allowlisted activity is retained and every interpolated field is escaped", () => {
  const id = 'x"><img src=x>';
  const logs = fold(start(id, { task: "PRIVATE", system: "PRIVATE", model: "<evil>" }),
    { agent: id, kind: "tool", name: "Bash", detail: "PRIVATE", arguments: "PRIVATE" },
    { agent: id, kind: "tool", name: "PRIVATE" },
    { agent: id, kind: "code", code: "PRIVATE", output: "PRIVATE", exit_code: 1 },
    { agent: id, kind: "text", text: "PRIVATE" },
    { agent: id, kind: "reasoning", text: "PRIVATE" },
    { agent: id, kind: "agent_finished", ok: false, error: "PRIVATE", text: "<script>&",
      time: '"><svg>', calls: [{ model: "unconfirmed", model_source: "declared" }] });
  assert.doesNotMatch(JSON.stringify([...logs]), /PRIVATE/);
  const html = renderAgentLogs(logs);
  assert.match(html, /Running a command/);
  assert.match(html, /Failed/);
  assert.match(html, /&#60;script&#62;&#38;/);
  assert.match(html, /Cost unknown/);
  assert.doesNotMatch(html, /<img|<script|<evil|<svg|PRIVATE|Reported|\$0|0 tokens/);
});

test("long runs keep a bounded view with visible truncation", () => {
  const logs = fold(null, note({ message: "unknown" }));
  assert.equal(renderAgentLogs(logs), "");
  for (let i = 0; i < 300; i++) recordAgentEvent(logs, start("plan-" + i, { step: "plan" }));
  assert.ok(logs.size <= 128);
  const agent = "plan-299";
  for (let i = 0; i < 300; i++) recordAgentEvent(logs, { agent, kind: "tool", name: "Read" });
  recordAgentEvent(logs, { agent, kind: "agent_finished", ok: true, text: "z".repeat(300000) });
  assert.ok(logs.get(agent).events.length <= 120);
  assert.ok(JSON.stringify(logs.get(agent)).length < 40000);
  assert.match(renderAgentLogs(logs, agent), /Earlier activity omitted/);
  assert.match(renderAgentLogs(logs, agent), /Requested GPT-6.3 Astra/);
});
