import assert from "node:assert/strict";
import { test } from "node:test";
import { createRun, feedAll } from "../../src/agent_arena/stage/graph.mjs";
import { stateLabel, titleOf } from "../../src/agent_arena/stage/conversation.mjs";
import { setupHTML, researchHTML } from "../../src/agent_arena/stage/research.mjs";

const models = ["claude:haiku", "claude:haiku"];
function activity() {
  const run = createRun("scratch");
  feedAll(run, [{kind:"run_started",agent:"run",mode:"flow",spec:{
    research:{models, rounds:2, minutes:7, usd:"1.00"},
  }}]);
  let n = 0;
  for (const entry of [{note:"One's note",message:"<img title='hello'>"}, {note:"Two's note"}, {}, {message:"Hello back!"}]) {
    const participant = "p" + (1 + n % 2), turn = 1 + Math.floor(n++ / 2);
    const agent = participant + "_t" + turn;
    feedAll(run, [
      {kind:"agent_started",agent,participant,turn,model:"haiku",provider:"claude"},
      {kind:"agent_finished",time:"2026-12-21T10:00:00Z",agent,ok:true,
        text:JSON.stringify(entry),cost_usd:n === 4 ? null : "0.001",
        calls:[{model:"actual",model_source:"reported",input:3,output:n === 1 ? null : 6}]},
    ]);
  }
  feedAll(run,[{agent:"run",kind:"run_finished",state:"unverified",final:"Session recorded"}]);
  return run;
}

test("setup discloses subscription starts and quiet turns, without an objective", () => {
  const html = setupHTML([{id:"claude:haiku",name:"<model>",check:{ok:true}}]);
  assert.match(html,/subscription only/);
  assert.match(html,/even a quiet one/);
  assert.match(html,/disabled>Start session/);
  assert.doesNotMatch(html,/<model>|textarea|name="task"/);
  assert.doesNotMatch(setupHTML([]),/Start session/);
});

test("history distinguishes research sessions without naming them after notes", () => {
  const r = { research: true, title: "Research · Open session", started: "2026-01-01T12:00:00Z" };
  assert.notEqual(titleOf(r), titleOf({ ...r, started: "2026-01-01T12:00:20Z" }));
  assert.equal(titleOf({ ...r, label: "Personal label" }), "Personal label");
  assert.equal(titleOf({ ...r, research: false }), r.title);
  assert.equal(titleOf({ ...r, started: "" }), r.title);
});

test("ordinary sessions keep their gate labels and observation has no test claim", () => {
  const r = {mode:"flow",state:"unverified",outcome:"unverified"};
  assert.equal(stateLabel(r),"Unverified");
  assert.equal(stateLabel({...r,research:true}),"Session complete");
  assert.equal(stateLabel({...r,research:true,paused:true}),"Paused");
});

test("Research distinguishes an unstarted session from unknown charges after dispatch", () => {
  const run = createRun("blocked");
  feedAll(run, [{kind:"run_started",agent:"run",mode:"flow",spec:{
    research:{models, rounds:2, minutes:7, usd:"1.00"},
  }}]);
  const end = {kind:"run_finished",agent:"run",state:"failed",reason:"p1_t1: Use claude auth login.",cost_usd:null};
  const show = (calls) => researchHTML({...run, end:{...end, calls}}, "Failed", false);
  assert.match(show(0),/Agent 1 · Round 1 · Use claude auth login\. · No agent calls/);
  assert.doesNotMatch(show(0),/p1_t1|Cost unknown|\$0\.00/);
  for (const count of [1, undefined]) assert.match(show(count),/Cost unknown/);
  feedAll(run, [{kind:"agent_started",agent:"p1_t1-1",participant:"p1",turn:1,provider:"claude",model:"haiku"}]);
  assert.doesNotMatch(show(0),/No agent calls/);
});

test("replay separates identical-model seats, chat and observer notes and escapes content", () => {
  const run = activity();
  const show = researchFilter => researchHTML({...run,researchFilter},"Session complete",false);
  assert.equal(run.logs.size,0);
  const all = show("all");
  assert.match(all,/One&#39;s note/);
  assert.match(all,/Two&#39;s note/);
  assert.match(all,/Quiet turn/);
  assert.match(all,/Tokens unknown/);
  assert.match(all,/Cost unknown/);
  assert.match(all,/3 tokens in · 6 out/);
  assert.doesNotMatch(all,/<img|0 out|\$0\.00|data-do="accept"/);
  assert.match(show("p1"),/One&#39;s note/);
  assert.doesNotMatch(show("p1"),/Two&#39;s note|Hello back|img title/);
  assert.match(show("p2"),/Two&#39;s note/);
  assert.doesNotMatch(show("p2"),/One&#39;s note|Hello back|img title/);
  assert.match(show("group"),/&#60;img title=.*Hello back!/s);
  assert.doesNotMatch(show("group"),/&#39;s note|Quiet turn/);
});
