import assert from "node:assert/strict";
import { test } from "node:test";
import {
  canApprove, limitSummary, proposalHTML, sidebarHTML, startedRun, stateLabel,
} from "../../src/agent_arena/stage/conversation.mjs";
import { createRun, feedAll, graphOf } from "../../src/agent_arena/stage/graph.mjs";
import {
  askHTML, canAccept, canContinue, resultHTML, timelineHTML, usageLabel,
} from "../../src/agent_arena/stage/timeline.mjs";

let seq = 0;
const event = (kind, data = {}, agent = "run") => {
  seq += 1;
  return { agent, kind, seq, time: new Date(seq * 1000).toISOString(), ...data };
};
const start = (mode, data = {}) => event("run_started", { mode, ...data });
const fold = (...events) => feedAll(createRun("sample"), events);
const plan = (request, draft = {}) => proposalHTML({
  text: "Fix the tests", proposal: {request}, ...draft,
}, null, { ready: true, input: "" });

test("match a fast launch without opening a historic run that recycled its process id", () => {
  const reply = { pid:7, mode:"flow", asked_at:"2026-01-10T12:00:00.000Z" };
  const run = { pid:7, mode:"flow", started:reply.asked_at, state:"done" };
  const previous = [{...run, started:"2025-01-10T12:00:00Z"}, {...run, mode:"ask"}, {...run, pid:6}];
  assert.equal(startedRun(previous, reply), undefined);
  assert.equal(startedRun([...previous, run], reply), run);
});

test("approval is bound to the checked request and blocked by pending work", () => {
  const text = "Fix this";
  const request = { text, spec: { task: text } };
  const proposal = { revision: "checked", request, ready: true };
  const state = { room: {kind:"draft"}, draft: {text, proposal} };
  assert.ok(canApprove(state, ""));
  for (const change of [{text:"other"}, {checking:true}, {editing:true}, {error:"no"}, {pendingLimits:{dirty:true}},
    {proposal:{...proposal,ready:false}}, {proposal:{...proposal,revision:""}},
    {proposal:{...proposal,request:{...request,spec:{task:"different"}}}}]) {
    assert.equal(canApprove({...state, draft:{...state.draft,...change}}, ""), false);
  }
  for (const change of [{room:{kind:"run"}}, {busy:"start"}, {resolving:true}, {intentCard:{kind:"clarify"}}]) {
    assert.equal(canApprove({...state,...change}, ""), false);
  }
  assert.equal(canApprove(state, "new text"), false);
  for (const wrong of [{mode:"ask",cwd:"other"}, {mode:"flow",repo:"other"}, {mode:"flow",spec:{task:text,repo:"other"}}]) {
    const draft = {repo:"project",text,proposal:{...proposal,request:{...request,...wrong}}};
    assert.equal(canApprove({...state,draft}, ""),false);
  }
});

test("show commands, access, limits and protection even outside a standard build", () => {
  const html = plan({mode:"flow",spec:{
    sandbox_checks:false, protect:["test/*"], limits:{minutes:12,calls:7,parallel:2,retries:0},
    nodes:[{kind:"agent", model:"codex:fixture",access:"write"},
      {kind:"verify", id:"check", command:"python3 verify.py <in>"},
      {kind:"swarm", code:true, models:["claude:fixture"]}],
  }});
  for (const detail of ["python3 verify.py &#60;in&#62;", "Can write files", "test/*",
    "outside the sandbox", "run Python", "12 min", "7 calls", "2 at once","No dollar limit"]) {
    assert.ok(html.includes(detail), detail);
  }
  assert.match(limitSummary({calls:1,usd:"0.03"}), /1 call · \$0\.03 limit/);
  assert.match(plan({mode:"build",agent:"codex:x",protect:["locked/*"]}), /locked\/\*/);
  const question = plan({mode:"ask",agents:"openai:x",cwd:"project"});
  assert.doesNotMatch(question,/Read tools enabled|Read-only project access/);
  assert.match(question,/No file tools/);
});

test("sidebar deduplicates continued sessions, keeps pinned turns and escapes user data", () => {
  const runs = [
    {name:"third",title:"<img>",continues:"second",mode:"ask",state:"done"},
    {name:"second",title:"hidden parent",continues:"first",mode:"ask",state:"done"},
    {name:"first",title:"keep this",pinned:true,mode:"ask",state:"done"},
    {name:"old",title:"archived",archived:true},
  ];
  const html = sidebarHTML({projects:[{name:"<folder>",path:'a"b',branch:"dev"}],
    runs,room:{name:"third"}, draft:{pendingText:"unsent"}}, () => "");
  assert.match(html,/&#60;img&#62;/);
  assert.match(html,/&#60;folder&#62;/);
  assert.match(html,/keep this/);
  assert.match(html,/unsent/);
  assert.doesNotMatch(html,/hidden parent|archived|<img>|<folder>/);
});

test("only an offered, exact revision can be accepted, and never twice", () => {
  const end = {ok:true,revision:"current",branch:"proposal"};
  const run = {name:"sample",meta:{repo:"project",destination:{ref:"refs/heads/test"}},end};
  const offer = {accept:true,revision:"current"};
  assert.ok(canAccept(run, offer));
  for (const change of [{accept:false},{kept:true},{error:"changed"},{revision:"replaced"}]) {
    assert.equal(canAccept(run,{...offer,...change}),false);
    assert.doesNotMatch(resultHTML(run, {}, {...offer,...change}, {}),/data-do="keep"/);
  }
  for (const change of [{ok:false},{stopped:true},{revision:""}]) {
    assert.equal(canAccept({...run,end:{...end,...change}},offer),false);
  }
  assert.match(resultHTML(run, {}, offer, {}),/data-revision="current"/);
});

test("unknown and interrupted costs are never displayed as free", () => {
  const totals = {calls:2,estimated:false,priced:true,cost:0};
  for (const label of [usageLabel({end:{calls:3,cost_usd:null}}, totals),
    usageLabel({end:null}, {...totals,priced:false})]) {
    assert.match(label,/Cost unknown/);
    assert.doesNotMatch(label,/\$0/);
  }
  assert.match(usageLabel({end:{calls:2,cost_usd:"0.30"}}, totals), /2 calls · \$0.30/);
});

test("read-only answers require completed, successful sessions to continue", () => {
  const run = fold(start("ask"), event("agent_started",{provider:"codex"},"cli"));
  assert.equal(canContinue(run),false);
  assert.match(askHTML(run),/Interrupted/);
  assert.match(askHTML(run,true),/Working/);
  feedAll(run,[event("agent_finished",{ok:true,session:"kept",text:"<img> `safe`\n```js\n<x>\n```"},"cli"),
    event("run_finished",{ok:true})]);
  assert.ok(canContinue(run));
  assert.match(askHTML(run),/&#60;img&#62; <code>safe<\/code>/);
  assert.doesNotMatch(askHTML(run),/<img>|<x>/);
  run.end.stopped = true;
  assert.equal(canContinue(run), false);
});

test("a passed command cannot hide a subsequently rejected step", () => {
  const candidate = {step:"tests",lane:"b1",visit:1,revision:"candidate"};
  const run = fold(start("flow"),event("step_started",{...candidate,type:"check"}),
    event("check",{...candidate,status:"PASS",name:"tests",command:"python3 test.py"}),
    event("step_finished",{...candidate,outcome:"error",detail:"Approved an earlier candidate"}));
  assert.match(timelineHTML(run, [], false),/Approved an earlier candidate/);
  run.steps[0].outcome = "pass";
  assert.doesNotMatch(timelineHTML(run, [], false),/Ran tests|earlier candidate/);
});

test("a stale or malformed direct review never reads as approval", () => {
  const run = fold(start("build",{builders:1,checks:["tests"]}),
    event("agent_started",{provider:"codex"},"round-1"),
    event("agent_finished",{ok:true},"round-1"),
    event("check",{round:1,name:"tests",revision:"tested",status:"PASS"}),
    event("agent_started",{provider:"claude"},"review-1"),
    event("agent_finished",{ok:true},"review-1"),
    event("review",{approved:true,revision:"different",findings:[]},"review-1"),
    event("run_finished",{ok:false,revision:"tested"}));
  assert.doesNotMatch(timelineHTML(run,[],false),/Approved this revision/);
  run.agents.get("review-1").review.revision = "tested";
  run.end.ok = true;
  assert.match(timelineHTML(run,[],false),/Approved this revision/);
  run.agents.get("review-1").review.findings = ["A defect remains."];
  assert.doesNotMatch(timelineHTML(run,[],false),/Approved this revision/);
});

test("a retry after interruption belongs only to the resumed step", () => {
  const step = {type:"build",step:"edit",lane:"b1",visit:1};
  const run = fold(start("flow"),event("step_started",step),event("agent_started",step,"editor"),
    event("run_resumed",{limits:{calls:4}}),event("step_started",step),
    event("agent_started",step,"editor"),event("agent_finished",{text:"new text",ok:true},"editor"),
    event("step_finished",{...step,outcome:"pass"}));
  const html = timelineHTML(run,[],false);
  assert.match(html,/cut short.*Resumed from checkpoint.*new text/s);
  assert.equal(html.match(/new text/g).length,1);
});

test("paused work retains pending guidance and never promises a complete answer", () => {
  const spec = {nodes:[{id:"edit",kind:"build",model:"codex:fixture"},
    {id:"deliver",kind:"deliver"}],edges:[{from:"edit",to:"deliver"}],limits:{calls:4}};
  const run = fold(start("flow",{spec,task:"Fix this",repo:"project"}),
    event("step_started",{step:"edit",type:"build",lane:"b1"}),
    event("step_finished",{step:"edit",outcome:"pass",lane:"b1"}),
    event("run_finished",{ok:false,paused:true,stopped:true,state:"stopped",reason:"On hold",
      final:"stopped",lanes:[{lane:"b1",state:"paused"}]}));
  const pending = [{id:"n",kind:"note",to:"all",value:"Keep it small"}];
  const nodes = graphOf(run,false,pending).columns.flat();
  assert.equal(nodes.find((n)=> n.kind==="result").head,"Paused");
  const take = nodes.find((n)=>n.id==="b1");
  assert.equal(take.phase,"paused");
  assert.match(JSON.stringify(take),/"state":"sent"/);
  assert.match(timelineHTML(run,pending,false),/Sent/);
  const partial = resultHTML(run,{resumable:true},null,{},"","Plan only");
  assert.match(partial,/Partial work/);
  assert.doesNotMatch(partial,/View answer|Accept changes/);
  feedAll(run,[event("run_resumed",{}),event("note",{re:"n",seat:"b1",state:"answered",message:"Acknowledged"})]);
  assert.match(timelineHTML(run,pending,true),/Paused.*Resumed from checkpoint.*Acknowledged/s);
});

test("a returned swarm answer may have failed its optional tests", () => {
  const run = fold(start("swarm"),event("check",{name:"unit",status:"FAIL"}),event("run_finished",{ok:true}));
  const summary = {mode:"swarm",state:"done",outcome:"failed"};
  assert.equal(stateLabel(summary),"Checks failed");
  assert.match(resultHTML(run,summary,null,{}),/Checks failed/);
});
