import { test } from "node:test";
import { strict as assert } from "node:assert";
import { panelHTML, comparison } from "../../src/agent_arena/stage/evals.mjs";

const defaults = { tasks: 2, repeats: 2, seconds: 60, minutes: 10, usd: "3", max_calls: 20, rounds: 1, delay_minutes: 0 };

test("Evals presents separate offline scheduling and read-only live history", () => {
  const offline = panelHTML({ mode:"offline", defaults, history:[] });
  assert.match(offline, /Run offline/);
  assert.match(offline, /Schedule for an idle Mac/);
  assert.match(offline, /No provider calls/);
  assert.match(offline, /Gemini · future adapter/);
  assert.doesNotMatch(offline, /name="(?:provider|model|repo)"/);
  const live = panelHTML({ mode:"live", history:[] });
  assert.match(live, /No live results/);
  assert.match(live, /one-use CLI approval/);
  assert.doesNotMatch(live, /<form|type="submit"|Run offline/);
});

test("show measured sample sizes and uncertainty without pricing missing evidence as zero", () => {
  const item = { passed: 1, n:2, interval:[0.095,0.905], dispatches:1, usd:null,
    input:0,output:null,median_seconds:0.05,regressions:1,scope:1,recovered:0,recoveries:0 };
  const table = comparison({ n:2,arms:{claude:item,codex:item,orchestrator:item} });
  assert.match(table, /50%/);
  assert.match(table, /10% – 91%/);
  assert.match(table, /Unknown/);
  assert.doesNotMatch(table, /\$0|Gemini/);
  const stopped = comparison({n:0,state:"stopped"});
  assert.match(stopped,/No complete groups/);
  assert.doesNotMatch(stopped,/0%|0\/0/);
});

test("live history shows the approved billing choices and labels older plans", () => {
  const plan = { mode:"live", id:"example", rounds:1, panel:[], harness:{}, models:{} };
  const stats = { usage:{}, version:"abc", n:0 };
  const render = () => panelHTML({mode:"live",batch:{trials:[],plan,stats},history:[]});
  assert.match(render(), /Subscription requested \(legacy plan\)/);
  plan.billing = { claude:"subscription", codex:"api" };
  assert.match(render(), /Claude Code · subscription \/ Codex · API credits/);
  assert.doesNotMatch(render(), /Subscription trials only|<form|type="submit"/);
});

test("evidence path and diagnostic text are inert in the evaluation sheet", () => {
  const untrusted = '<img src=x onerror="alert()">';
  const plan = {id:"test",rounds:1,panel:[],harness:{},models:{}};
  const row = {arm:"claude",task:untrusted,scope:[untrusted],status:"failed",dispatches:[]};
  const stats = {usage:{},version:"abc",reason:untrusted,n:0};
  const body = panelHTML({mode:"offline",batch:{trials:[row],plan,stats},history:[]});
  assert.match(body,/&#60;img/);
  assert.doesNotMatch(body,/<img/);
});
