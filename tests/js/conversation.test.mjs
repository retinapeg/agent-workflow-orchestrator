import assert from "node:assert/strict";
import { test } from "node:test";
import {
  canAdjustTeam, canApprove, limitSummary, proposalHTML, sidebarHTML, startedRun, stateLabel, welcomeHTML,
} from "../../src/agent_arena/stage/conversation.mjs";
import { createRun, feedAll, graphOf } from "../../src/agent_arena/stage/graph.mjs";
import { flowProposal } from "../../src/agent_arena/stage/composer.mjs";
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

test("approval names the checked branch even when sidebar metadata is stale", () => {
  const spec = {repo:"project",task:"Fix app",limits:{calls:3},nodes:[{kind:"build",model:"codex"}]};
  const proposal = flowProposal({spec,repo_head:"a".repeat(40),repo_branch:"other"}, ["codex"]);
  const html = proposalHTML({proposal,repo:"project",text:spec.task}, {name:"project",branch:"stale"},
    {ready:true,input:""});
  assert.match(html, /project · other · aaaaaaaa/);
  assert.doesNotMatch(html, /stale/);
});

test("proposal describes grouped checks and warns when independent acceptance is unavailable", () => {
  const spec = {check_all:true,nodes:[
    {kind:"build",model:"codex:x"},
    {kind:"check",id:"python",command:"pytest"},
    {kind:"check",id:"js",command:"node --test"},
  ]};
  const html = () => plan({mode:"flow",spec});
  assert.match(html(), /All suites run on the same commit/);
  assert.match(html(), /Acceptance requires a review from a different provider/);
  spec.nodes.push({kind:"review",model:"codex:y"});
  assert.match(html(), /different provider/);
  spec.nodes.push({kind:"review",model:"claude:x"});
  assert.doesNotMatch(html(), /different provider/);
  const checks = plan({mode:"flow",spec:{nodes:spec.nodes.slice(1,3),limits:{calls:0,minutes:5}}});
  assert.match(checks, /No model calls/);
  assert.doesNotMatch(checks, /different provider|repair decision/);
});

test("a team preview shows separate builders and who checks the combined change", () => {
  const spec = {limits:{calls:4,parallel:2,retries:0},nodes:[
    {kind:"plan",model:"claude:x"},
    {kind:"build",model:"codex:x",models:["codex:x"],takes:2,split:true},
    {kind:"merge"},{kind:"check",id:"tests",command:"pytest"},
    {kind:"review",model:"claude:x",independent:true},{kind:"deliver"},
  ]};
  const html = plan({mode:"flow",spec});
  for (const detail of ["Engineering team","2 builders","Combine changes locally","4 calls",
    "Independent review required","tests the combined changes","You decide whether to accept"]) {
    assert.ok(html.includes(detail),detail);
  }
  assert.doesNotMatch(html, /already accepted|accepted changes|Read-only question/);
  assert.match(limitSummary({...spec.limits,usd:"2"}),/1 at once · \$2 limit/);
  assert.doesNotMatch(html, /Codex does not confirm/);
  spec.limits.usd = "2";
  assert.match(plan({mode:"flow",spec}), /Codex does not confirm.*before another call/);
  spec.nodes[1].model = spec.nodes[1].models[0] = "claude:y";
  assert.doesNotMatch(plan({mode:"flow",spec}), /Codex does not confirm/);
});

const teamSpec = {
  limits:{calls:7,parallel:2,retries:0,cycles:1},nodes:[
    {id:"plan",kind:"plan",model:"claude:sonnet"},
    {id:"build",kind:"build",model:"codex:x",takes:2,split:true,require_files:true},
    {id:"merge",kind:"merge"},{id:"tests",kind:"check",command:"pytest"},
    {id:"review",kind:"review",model:"claude:sonnet",independent:true},
    {id:"deliver",kind:"deliver"},
    {id:"recover",kind:"plan",model:"codex:gpt-6.3-astra",recovery:true},
    {id:"repair",kind:"build",model:"codex:x"},
  ],edges:[
    {from:"plan",to:"build"},{from:"build",to:"merge"},{from:"merge",to:"tests"},
    {from:"tests",to:"review",when:"pass"},{from:"review",to:"deliver",when:"approved"},
    {from:"tests",to:"recover",when:"fail",max:1},{from:"recover",to:"repair"},{from:"repair",to:"tests"},
  ],
};

test("approval distinguishes team size from the number that can work at once", () => {
  const spec = structuredClone(teamSpec);
  const html = () => plan({mode:"flow",spec});
  spec.nodes[1].takes = 3;
  spec.limits.calls = 8;
  assert.match(html(),/8 calls · 3 builders · 2 at once/);
  spec.nodes[1].adaptive = true;
  spec.limits.usd = "5";
  assert.match(html(),/8 calls · up to 3 builders · 1 at once · \$5 limit/);
  spec.nodes[1].split = false;
  assert.doesNotMatch(html(),/calls · up to 3 builders/);
});

test("team approval names the optional recovery planner, handoffs and overall limits", () => {
  const spec = structuredClone(teamSpec);
  const html = () => plan({mode:"flow",spec}, {rechecked:"New plan. The original run is unchanged."});
  for (const part of ["Recovery plan", "GPT-6.3 Astra requested", "Repair", "7 calls",
    "one recovery", "handoff", "Independent review required", "The original run is unchanged."]) {
    assert.ok(html().includes(part),part);
  }
  assert.doesNotMatch(html(),/No repair loop|different provider/);
  assert.doesNotMatch(html(),/up to 2 builders/);
  spec.nodes[1].adaptive = true;
  assert.match(html(),/up to 2 builders/);
  spec.nodes.find(n=>n.recovery).model = "claude:claude-fable-5-2";
  assert.match(html(), /Claude Fable 5\.2 requested/);
  spec.nodes.find(n=>n.recovery).model = "claude:fable";
  assert.doesNotMatch(html(), /Fable 5\.2/);
});

test("one builder can change teams and recover after review without claiming a merge", () => {
  const spec = structuredClone(teamSpec);
  spec.nodes = spec.nodes.filter(n => !["merge","plan"].includes(n.id));
  spec.nodes[0] = {id:"build",kind:"build",model:"codex:x"};
  spec.edges = spec.edges.filter(e=>e.from!=="plan" && e.from!=="merge");
  spec.edges[0].to = "tests";
  spec.limits = {calls:5,parallel:1,cycles:1,retries:0};
  assert.equal(canAdjustTeam(spec),true);
  const html = plan({mode:"flow",spec});
  assert.match(html,/review finds a defect/);
  assert.match(html,/Recovery plan.*GPT-6\.3 Astra requested/);
  assert.doesNotMatch(html,/Merge|handoff|2 builders/);
  spec.nodes = spec.nodes.filter(n=>!n.recovery);
  assert.equal(canAdjustTeam(spec),false);
});

test("failed file-scoped teams distinguish approving recovery from rechecking saved work", () => {
  const run = fold(start("flow",{spec:structuredClone(teamSpec),destination:{checkout:"project"}}),
    event("run_finished",{state:"failed",ok:false,revision:"1234",branch:"saved"}));
  const summary = {team_failure:"The same tests failed before and after the merge.",resumable:true,
    resume:{same:true,say:"Nothing in this run has changed since it stopped. Resume would run tests again on the same commit 1234."}};
  const html = resultHTML(run,summary,null,{},false);
  assert.match(html,/The same tests failed before and after the merge/);
  assert.match(html,/data-do="preview-recovery" data-run="sample"[^>]*>Preview recovery/);
  assert.match(html,/Nothing in this run has changed since it stopped/);
  assert.doesNotMatch(html,/data-do="keep"|data-do="preview-local"/);
  assert.match(resultHTML(run,{},null,{},false), /Preview recovery/);
  assert.match(resultHTML(run,summary,null,{},"start"), /data-do="preview-recovery"[^>]*disabled/);
  run.meta.spec.nodes[1].require_files = false;
  assert.doesNotMatch(resultHTML(run,{},null,{},false),/Preview recovery/);
  run.meta.spec = teamSpec;
  delete run.meta.destination;
  assert.doesNotMatch(resultHTML(run,summary,null,{},false),/Preview recovery/);
});

test("adaptive teams display only assigned seats, with no peer tooling promised in private mode", () => {
  const spec = structuredClone(teamSpec);
  spec.nodes[1].adaptive = true;
  spec.context = "none";
  assert.doesNotMatch(plan({mode:"flow", spec}), /share handoff notes/);
  const run = fold(start("flow",{repo:"project",spec,lanes:["b1","b2"]}),
    event("note",{shared:[{lane:"b1",part:"core",needs:[],files:["core.py"]}]}));
  const graph = graphOf(run, true, []);
  assert.deepEqual(graph.seats.filter(s => s.step === "build").map(s => s.lane),["b1"]);
});

test("a merged candidate can pass without ever running its optional recovery steps", () => {
  const run = fold(start("flow",{repo:"project",spec:teamSpec,lanes:["b1","b2"]}),
    event("run_finished",{ok:true,state:"passed",branch:"saved"}));
  const graph = graphOf(run, false, []);
  const recovery = graph.seats.filter((seat)=>["recover","repair"].includes(seat.step));
  assert.deepEqual(recovery.map((seat)=>seat.role),["plans","builds"]);
  assert.deepEqual(recovery.map((seat)=>seat.state),["planned","planned"]);
  assert.doesNotMatch(resultHTML(run,{},null,{},false),/Preview recovery/);
  // Overnight, merged work can have a repair step without a planner.
  const spec = structuredClone(teamSpec);
  spec.nodes = spec.nodes.filter((n)=>n.id!=="recover");
  spec.edges = [...spec.edges.filter((e)=>![e.from,e.to].includes("recover")), {from:"tests",to:"repair",when:"fail"}];
  const plain = fold(start("flow",{repo:"project",spec,lanes:["b1","b2"]}),
    event("run_finished",{ok:true,state:"passed",branch:"saved"}));
  const [repair] = graphOf(plain, false, []).seats.filter((seat)=>seat.step==="repair");
  assert.deepEqual([repair.state,repair.part],["planned","repairs the merged change"]);
  const step = {lane:"m",step:"repair",type:"build",model:"codex:x",visit:1};
  assert.match(timelineHTML(fold(start("flow",{spec}),event("step_started",step)),[],true),/Repairing the change/);
});

test("recovery work and blockers are shown once for the appropriate attempt", () => {
  const recover = {lane:"m",step:"recover",type:"plan",model:"codex:gpt-6.3-astra",visit:1};
  const repair = {lane:"m",step:"repair",type:"build",model:"codex:x",visit:1};
  const message = "The owner reserved <core.py>.";
  const run = fold(start("flow",{spec:teamSpec}),
    event("note",{what:"team_message",message:"Builder 1 to Builder 2 · Check <schema>."}),
    event("step_started",recover));
  assert.match(timelineHTML(run,[],true), /Builder 1 to Builder 2 · Check &#60;schema&#62;.*GPT-6\.3 Astra requested.*Planning recovery/s);
  feedAll(run,[event("note",{what:"team_blocked",message}),event("step_finished",{...recover,outcome:"error",detail:message}),
    event("run_finished",{state:"failed",ok:false,reason:"The team stopped. " + message})]);
  const full = timelineHTML(run,[],false)+resultHTML(run,{},null,{},false);
  assert.equal(full.match(/owner reserved/g)?.length,1);
  assert.doesNotMatch(full,/<core.py>/);
  feedAll(run,[event("run_resumed",{}),event("step_started",repair)]);
  assert.match(timelineHTML(run,[],true),/Repairing the change/);
  feedAll(run,[event("step_finished",{...repair,outcome:"error",detail:"Conflict"}),
    event("run_finished",{state:"failed",ok:false,reason:"Conflict"})]);
  const result = resultHTML(run,{},null,{},false);
  assert.match(result,/Conflict/);
  assert.doesNotMatch(result,/owner reserved/);
});

test("code kept for the owner asks for his decision and never offers recovery", () => {
  const message = "Stopped before building. NOTES.md (line 3) keeps <total>() in core.py for you.";
  const destination = {ref:"refs/heads/main",checkout:"/project"};
  const stop = [event("note",{what:"team_blocked",message,owner:[{file:"core.py",functions:["total"]}]}),
    event("run_finished",{state:"failed",ok:false,reason:"plan: " + message})];
  for (const spec of [teamSpec, {nodes:[{id:"plan",kind:"plan"},{id:"build",kind:"build"}],limits:{}}]) {
    const run = fold(start("flow",{spec,destination,repo:"/project"}), ...stop);
    const result = resultHTML(run,{},null,{},false);
    assert.match(result,/Needs your decision/);
    assert.match(result,/keeps &#60;total&#62;\(\) in core\.py for you/);
    assert.match(result,/data-do="preview-owner"[^>]*>Allow for one run/);
    assert.match(result,/Nothing starts until you approve/);
    assert.doesNotMatch(result,/Preview recovery|Team blocked|plan: Stopped/);
    feedAll(run,[event("run_resumed",{}),event("run_finished",{state:"failed",ok:false,reason:"Conflict"})]);
    assert.doesNotMatch(resultHTML(run,{},null,{},false),/Allow for one run/);
  }
});

test("legacy builder summaries are delivery evidence, not replies to each steering note", () => {
  const notes = ["Change the model","Use more agents","Add another planner"].map((value,i)=>
    ({id:"n"+i,value,kind:"note",to:"all"}));
  const receipts = ["b1","b2"].flatMap(seat=>notes.map(note=>event("note",{
    re:note.id,seat,by:"codex:gpt-6.3-astra",step:"build",visit:1,state:"answered",
    evidence:{type:"build"},message:"Generic builder summary",
  })));
  const run = fold(start("flow",{spec:teamSpec}),...receipts,
    event("note",{re:"n1",seat:"m",by:"claude:sonnet",step:"review",state:"answered",
      evidence:{type:"review"},message:"Reviewed the schema.",raw:'{"reply":"Reviewed the schema."}'}));
  const html = timelineHTML(run,notes,false);
  for (const note of notes) assert.ok(html.includes(note.value));
  assert.equal(html.match(/Received 3 notes/g)?.length,2);
  assert.doesNotMatch(html,/GPT-6\.3 Astra|Generic builder summary/);
  assert.equal(html.match(/Replied to your note/g)?.length,1);
  assert.match(html,/Reviewed the schema/);
  assert.equal(run.receipts.get("n0|b1").state,"received");
});

test("a model supplied by the caller is not presented as a confirmed Codex model", () => {
  const step = {step:"build",type:"build",lane:"b1"};
  const render = (calls) => timelineHTML(fold(start("flow"), event("step_started", step),
    event("agent_started",{...step,provider:"codex",model:"gpt-6.2-sol"},"b1.build-1"),
    event("agent_finished",{ok:!!calls.length,calls},"b1.build-1"),
    event("step_finished",{...step,outcome:calls.length ? "pass" : "error"})),[],false);
  for (const calls of [[], [{model_source:"declared"}], [{model_source:"assumed"}]]) {
    assert.match(render(calls), /Codex · GPT-6.2 Sol requested/);
  }
  const confirmed = render([{model_source:"reported",model:"gpt-6.2-astra"}]);
  assert.match(confirmed, /GPT-6.2 Astra/);
  assert.doesNotMatch(confirmed, /Sol/);
});

test("a builder's summary keeps the file label and leaves local links inert in the full reply", () => {
  const step = {step:"build",type:"build",lane:"b2"};
  const text = "Updated [file.py](/private/tmp/work/file.py) to return `60`. <img src=x>";
  const run = fold(start("flow"), event("step_started",step),
    event("agent_started",step,"b2.build-1"),
    event("agent_finished",{ok:true,text},"b2.build-1"),
    event("step_finished",{...step,outcome:"pass"}));
  const html = timelineHTML(run,[],false);
  assert.match(html,/Updated file\.py to return <code>60<\/code>/);
  assert.match(html,/Agent response.*\/private\/tmp\/work/s);
  assert.doesNotMatch(html,/<img|<a /);
});

test("a queued step is not proof the requested Codex model started", () => {
  for (const type of ["build","swarm"]) {
    const step = {step:type,type,model:"codex:gpt-6.2-sol",lane:"b1"};
    const reason = "Unknown cost. Codex did not confirm which model ran.";
    const run = fold(start("flow"),event("step_started",step),
      event("note",{message:reason}),
      event("step_finished",{...step,outcome:"stopped",detail:reason}),
      event("run_finished",{ok:false,stopped:true,state:"out of budget",reason}));
    const html = timelineHTML(run,[],false);
    assert.match(html, /GPT-6.2 Sol requested.*No agent start recorded/);
    assert.ok(!html.includes(reason));
    assert.ok(resultHTML(run,{state:"stopped"},null,{}).includes(reason));
    assert.equal(run.notes[0].message,reason);
  }
});

test("split builders retain their assignments while active and after completion", () => {
  const a = {step:"build",type:"build",lane:"b1",job:"Repair the calendar"};
  const b = {...a,lane:"b2",job:"Fix conversion <logic>"};
  const run = fold(start("flow",{spec:{nodes:[{kind:"build",split:true,takes:2}]}}),
    event("step_started",a),event("step_started",b),
    event("step_finished",{...a,outcome:"pass"}));
  const html = timelineHTML(run,[],true);
  assert.match(html,/Builder 1.*Repair the calendar/s);
  assert.match(html,/Builder 2.*Fix conversion &#60;logic&#62;/s);
  assert.doesNotMatch(html,/Take 2|<logic>/);
});

test("an out-of-assignment change names the builder and files only for the matching stop", () => {
  const build = {step:"build",type:"build",lane:"b2"};
  const detail = 'Scope approval required outside this part: ["extra<file>.py"]';
  const run = fold(start("flow",{spec:{nodes:[{kind:"build",split:true,takes:2}]}}),
    event("step_started",build),
    event("note",{...build,warning:"undeclared",paths:["extra<file>.py"],message:"Unexpected file"}),
    event("step_finished",{...build,outcome:"error",detail}),
    event("run_finished",{ok:false,state:"failed",reason:"merge needs every take, and b2 build: "+detail}));
  const html = () => resultHTML(run,{state:"failed"},null,{});
  assert.match(html(),/Builder 2 changed .*extra&#60;file&#62;.py.*outside its assignment.*stopped before merging/);
  assert.doesNotMatch(html(),/merge needs|<file>|data-do="keep"/);
  assert.doesNotMatch(timelineHTML(run,[],false),/Scope approval required outside this part/);
  run.end.reason = "Another part failed during setup.";
  assert.match(html(),/Another part failed/);
  assert.doesNotMatch(html(),/outside its assignment/);
});

test("review must be independent of all merged writers, but only the winning competing take", () => {
  const build = {kind:"build",model:"codex:x",models:["codex:x","claude:y"],takes:2,split:true};
  const review = {kind:"review",model:"claude:z"};
  const spec = {nodes:[build,{kind:"merge"},review]};
  const html = () => plan({mode:"flow",spec});
  assert.match(html(), /Acceptance requires a review from a different provider/);
  assert.doesNotMatch(html(), /You decide whether to accept/);
  build.models = ["codex:x","codex:y","claude:z"]; // only two assigned parts
  assert.doesNotMatch(html(), /different provider/);
  build.models = ["codex:x","claude:y"];
  delete build.split;
  assert.match(html(), /different provider/); // custom workflow still merges both takes
  spec.nodes = [build,review];
  assert.doesNotMatch(html(), /different provider/);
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

test("present folders stay selectable without Git, while missing folders remain disabled", () => {
  const folder = { name: "Desktop notes", path: "/Desktop/notes", exists: true, git: false };
  const draft = { repo: folder.path };
  const html = sidebarHTML({ projects: [folder, {...folder, path: "/missing", exists: false}],
    runs: [], room: {kind:"draft"}, draft, selectedRepo: "/other" }, () => "");
  assert.match(html, /data-do="add-project"/);
  assert.match(html, /data-path="\/Desktop\/notes"[^>]*"\/Desktop\/notes">[\s\S]*?Read-only/);
  assert.match(html, /data-path="\/missing"[^>]*disabled/);
  const welcome = welcomeHTML(draft, folder);
  assert.match(welcome, /read-only/);
  assert.doesNotMatch(welcome, /test command|describe a change/);
});

test("only an offered, exact revision can be accepted, and never twice", () => {
  const end = {ok:true,revision:"current",branch:"proposal"};
  const run = {name:"sample",meta:{repo:"project",destination:{ref:"refs/heads/test"}},end};
  const offer = {accept:true,revision:"current"};
  assert.ok(canAccept(run, offer));
  for (const change of [{accept:false},{kept:true},{error:"changed"},{revision:"replaced"},{base:"current"},{stat:""}]) {
    assert.equal(canAccept(run,{...offer,...change}),false);
    assert.doesNotMatch(resultHTML(run, {}, {...offer,...change}, {}),/data-do="keep"/);
  }
  for (const change of [{ok:false},{stopped:true},{revision:""}]) {
    assert.equal(canAccept({...run,end:{...end,...change}},offer),false);
  }
  assert.match(resultHTML(run, {}, offer, {}),/data-revision="current"/);
  for (const result of [{...end,ok:false},{...end,stopped:true}]) {
    assert.doesNotMatch(resultHTML({...run,end:result}, {}, {...offer,kept:true}, {}),/Changes accepted/);
  }
  assert.doesNotMatch(resultHTML(run, {}, {...offer,stat:"",kept:true}, {}),/Changes accepted/);
});

test("a builder response is not evidence of a change, including in older logs", () => {
  const base = "a".repeat(40);
  const step = {step:"build",type:"build",lane:"b1",visit:1};
  const check = {step:"tests",lane:"b1",status:"FAIL",name:"b1.tests",revision:base,
    baseline:{revision:base,status:"FAIL"},existing:["test_a"],repair_blocked:"already failing",
    comparison:"Against aaaaaaaa · 23 tests failed on both revisions", detail:"23 failed, 211 passed"};
  const run = fold(start("flow",{base}),event("step_started",step),
    event("agent_started",{...step,provider:"codex"},"builder"),
    event("text",{text:"It works elsewhere."},"builder"),event("agent_finished",{ok:true},"builder"),
    event("note",{...step,what:"scope",before:base,revision:base,paths:[],message:"Changed in aaaaaaaa · []"}),
    event("step_finished",{...step,outcome:"pass",detail:"0 file(s) changed"}),
    event("check",check),event("run_finished",{ok:false,state:"failed",reason:"already failing",
      gates:{tests:"fail",review:"not run"}}));
  const html = timelineHTML(run,[],false);
  assert.equal(html.match(/No files changed/g)?.length,1);
  assert.doesNotMatch(html,/Updated the code|Changed in|Against aaaaaaaa/);
  assert.doesNotMatch(run.notes[0].message,/Changed in/);
  assert.match(html,/Same commit as baseline/);
  const summary = {state:"failed",resumable:true,baseline_failure:"No files changed, so 23 tests still fail on practice.",
    resume:{same:true,say:"Nothing in this run has changed since it stopped. Resume would run tests again on the same commit aaaaaaaa."}};
  const result = resultHTML(run,summary,null,{});
  assert.match(result,/23 tests still fail on practice/);
  assert.match(result,/Review · not run/);
  assert.match(result,/Resume would run tests again on the same commit/);
  assert.doesNotMatch(result,/this change can be accepted|Accept changes/);
  assert.doesNotMatch(result,/preview-local/);
  run.meta.destination = {ref:"refs/heads/practice",checkout:"9:1"};
  run.meta.spec = {nodes:[{id:"build",kind:"build"}]};
  assert.match(resultHTML(run,summary,null,{}),/data-do="preview-local"/);
  assert.equal(stateLabel(summary),"Failed");
});

test("a diagnostic offers a fresh proposal only for complete, isolated test failures", () => {
  const base = "a".repeat(40);
  const spec = {nodes:[{kind:"check",id:"tests",command:"node --test"}]};
  const results = (ok, overrides = {}) => {
    const run = fold(start("flow",{base,spec,destination:{checkout:"9:1"}}),
      event("check",{name:"tests",revision:base,sandboxed:true,status:ok?"PASS":"FAIL",...overrides}),
      event("run_finished",{state:ok?"passed":"failed",ok,gates:{tests:ok?"pass":"fail"},calls:0,final:"done"}));
    return resultHTML(run,{resumable:!ok,resume:{same:true,say:"Resume would run tests again, without model calls."}},null,{});
  };
  const failed = results(false);
  assert.match(failed,/Checks failed/);
  assert.match(failed,/preview-fix/);
  assert.match(failed,/without model calls/);
  assert.doesNotMatch(failed,/remaining agent calls|Accept changes|Cost unknown/);
  for (const changes of [{revision:"other"},{sandboxed:false},{repair_blocked:"missing dependency"},
    {environment:"network"},{name:"wrong"}]) assert.doesNotMatch(results(false,changes),/preview-fix/);
  const passed = results(true);
  assert.match(passed,/Checks passed/);
  assert.match(passed,/aaaaaaaa/);
  assert.doesNotMatch(passed,/preview-fix|View answer|Accept changes|Cost unknown/);
});

test("a diagnostic shows the recorded failure summary before opening the log", () => {
  const spec = {nodes:[{kind:"check",id:"tests",command:"pytest"}]};
  const run = fold(start("flow",{spec}),
    event("check",{step:"tests",name:"tests",command:"pytest",status:"FAIL",
      detail:"exit 1: 23 failed, 211 passed in 0.8s <tag>",feedback:"E assert False"}));
  const visible = timelineHTML(run,[],false).split("<details")[0];
  assert.match(visible,/23 failed, 211 passed/);
  assert.doesNotMatch(visible,/<tag>/);
});

test("changed files are attributed only to the corresponding visit and lane", () => {
  const visit = (lane, visit, paths) => {
    const s = {step:"build",type:"build",lane,visit};
    return [event("step_started",s), ...(paths ? [event("note",{...s,what:"scope",paths})] : []),
      event("step_finished",{...s,outcome:"pass"})];
  };
  const run = fold(start("flow"),...visit("b1",1,["app.py"]),...visit("b2",1,[]),
    ...visit("b1",2,[]),...visit("b1",3,null));
  const html = timelineHTML(run,[],false);
  assert.equal(html.match(/Updated the code/g)?.length,1);
  assert.match(html,/Take 2 · No files changed/);
  assert.doesNotMatch(html,/Revised the change/);
  assert.match(html,/No further changes/);
});

test("baseline and scope notes show test counts and real files in place of raw runner output", () => {
  const revision = "e".repeat(40);
  const run = fold(start("flow"),
    event("note",{what:"baseline",name:"javascript",status:"PASS",revision,passed_tests:1,
      excluded_tests:2,command:"node --test",detail:"ℹ duration_ms 55",message:"Before building · javascript · ℹ duration_ms 55"}),
    event("note",{what:"baseline",name:"api",status:"FAIL",revision,passed_tests:211,message:"Before building · api · 23 failed, 211 passed"}),
    event("note",{what:"scope",revision,paths:["<app>.py"],message:'Changed in eeeeeeee · ["<app>.py"]'}),
    event("note",{what:"scope",revision,paths:["two.py","three.py"],message:"raw list"}));
  const html = timelineHTML(run,[],false);
  assert.match(html,/Before building · JavaScript · 1 test passed · 2 excluded/);
  assert.match(html,/node --test/);
  assert.match(html,/23 failed, 211 passed/);
  assert.match(html,/1 file changed · eeeeeeee/);
  assert.match(html,/&#60;app&#62;\.py/);
  assert.match(html,/2 files changed · eeeeeeee/);
  assert.match(html,/two\.py\nthree\.py/);
  assert.doesNotMatch(html,/Changed in|<app>|raw list/);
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

test("a misrouted project request offers a preview without approving or replaying the answer", () => {
  const run = fold(start("ask",{question:"Get the demo working.", cwd:"/sample"}),
    event("run_finished",{ok:true}));
  const result = () => resultHTML(run, null, null, {}, false);
  assert.doesNotMatch(result(),/plan-work/);
  run.canPlan = true;
  assert.match(result(),/data-do="plan-work" data-run="sample"/);
  assert.doesNotMatch(result(),/data-do="start"|data-do="keep"/);
  run.end.stopped = true;
  assert.doesNotMatch(result(),/plan-work/);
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
  const step = {type:"build",step:"edit",lane:"b1",visit:1,model:"codex:fixture"};
  const run = fold(start("flow"),event("step_started",step),event("agent_started",step,"editor"),
    event("run_resumed",{limits:{calls:4}}),event("step_started",step),
    event("agent_started",step,"editor"),event("agent_finished",{text:"new text",ok:true},"editor"),
    event("step_finished",{...step,outcome:"pass"}));
  const html = timelineHTML(run,[],false);
  assert.doesNotMatch(html,/No agent start recorded/);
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
  feedAll(run,[event("run_resumed",{}),event("note",{re:"n",seat:"b1",state:"answered",raw:'{"reply":"Acknowledged"}',message:"Acknowledged"})]);
  assert.match(timelineHTML(run,pending,true),/Paused.*Resumed from checkpoint.*Acknowledged/s);
});

test("a returned swarm answer may have failed its optional tests", () => {
  const run = fold(start("swarm"),event("check",{name:"unit",status:"FAIL"}),event("run_finished",{ok:true}));
  const summary = {mode:"swarm",state:"done",outcome:"failed"};
  assert.equal(stateLabel(summary),"Checks failed");
  assert.match(resultHTML(run,summary,null,{}),/Checks failed/);
});

test("interrupted answers and invalid cost fields never present a free completed request", () => {
  const stopped = fold(start("ask"), event("agent_started", {provider:"codex"},"a"),
    event("agent_finished",{ok:false,error:"stopped",calls:[]},"a"),
    event("run_finished",{ok:false,stopped:true}));
  const label = usageLabel(stopped, {calls:0,cost:0,priced:true});
  assert.doesNotMatch(label,/0 calls|\$0/);
  assert.match(label,/Cost unknown/);
  assert.match(askHTML(stopped), /before.*answer/i);
  for (const amount of ["", " ", NaN, "invalid", -1, false, "Infinity", null]) {
    const run = fold(start("ask"),event("agent_started",{provider:"codex"},"a"),
      event("agent_finished",{ok:true,calls:[{}],cost_usd:amount},"a"));
    const totals = graphOf(run, false, []).totals;
    assert.match(usageLabel(run,totals),/Cost unknown/);
  }
});

test("timeline describes test attempts and steering replies without internal labels", () => {
  const step = {lane:"b1",step:"tests",type:"check",visit:1};
  const run = fold(start("flow"),event("step_started", step),
    event("check",{...step,name:"b1.tests",feedback:"several lines\nAssertionError: Invalid date\nFAILED (failures=1)",status:"FAIL"}),
    event("step_finished",{...step,outcome:"fail"}),
    event("note",{state:"answered",re:"note",by:"claude:fixture",seat:"b1",step:"review",outcome:"pass",evidence:{type:"review"},message:"Approved. approved"}));
  const html = timelineHTML(run,[{id:"note",kind:"note",to:"all",value:"Check that input."}],false);
  assert.match(html,/Tests · Failed/);
  assert.match(html,/Received your note/);
  assert.doesNotMatch(html,/b1\.tests|Approved\. approved|Replied to your note/);
});

test("answer formatting keeps code literal and never fetches or inserts model HTML", () => {
  const body = "## Why\n\n- First **finding**\n- `second` <img src=x>\n\n```js\n**literal**\n</pre>\n```\n![image](https://example.invalid/)";
  const run = fold(start("ask"),event("agent_started",{provider:"codex"},"a"),
    event("agent_finished",{ok:true,text:body},"a"));
  const html = askHTML(run);
  assert.match(html,/<li>First <strong>finding<\/strong><\/li>/);
  assert.match(html,/<code>second<\/code>/);
  assert.match(html,/<pre>.*\*\*literal\*\*\n&#60;\/pre&#62;/s);
  assert.doesNotMatch(html,/<img|href=|<script|src="https/);
});

test("missing dispatch charges override partial non-workflow totals", () => {
  for (const mode of ["ask","swarm","build"]) {
    const run = fold(start(mode),
      event("agent_started",{provider:"claude"},"one"),
      event("agent_finished",{ok:true,calls:[{}],cost_usd:"0"},"one"),
      event("agent_started",{provider:"codex"},"two"),
      event("agent_finished",{ok:false,calls:[],cost_usd:null},"two"),
      event("run_finished",{ok:false,stopped:true,calls:1,cost_usd:"0"}));
    const label = usageLabel(run, graphOf(run,false,[]).totals);
    assert.doesNotMatch(label,/\$0/);
    assert.match(label,/Cost unknown/);
  }
  const cut = fold(start("ask"),event("agent_started",{provider:"codex"},"one"));
  assert.match(resultHTML(cut, {state:"interrupted"}, null, {}),/Cost unknown/);
  assert.match(usageLabel(cut,{},true),/Waiting/);
  const exact = fold(start("flow"),event("agent_started",{provider:"codex"},"one"),
    event("run_finished",{calls:1,cost_usd:"0.30"}));
  assert.match(usageLabel(exact),/\$0.30/);
});

test("only the corresponding judge can claim an independent review", () => {
  function visit(visit, revision, model) {
    const common = {step:"judge",type:"review",lane:"b2",visit,revision,model};
    return [event("step_started",common),event("step_finished",{...common,outcome:"pass"})];
  }
  const run = fold(start("flow"),...visit(1,"old","codex:fixture"),...visit(2,"new","claude:fixture"),
    event("note",{state:"answered",re:"note",seat:"b2",step:"build",outcome:"fail",
      evidence:{type:"build"},message:"Approved: approved"}),
    event("run_finished",{ok:true,revision:"new",independent:{"b2.judge":true}}));
  const html = timelineHTML(run,[{id:"note",kind:"note",to:"all",value:"Check it"}],false);
  assert.equal(html.match(/Independent review/g)?.length,1);
  assert.doesNotMatch(html,/The reviewer approved the change|Attempt 2/);
  assert.match(html,/Take 2/);
  const reviewOnly = fold(start("build"),event("check",{name:"untested",command:"true",status:"PASS"}));
  assert.match(timelineHTML(reviewOnly,[],false),/No automated tests/);
  assert.doesNotMatch(timelineHTML(reviewOnly,[],false),/Untested · Passed/);
});

test("the failed test shows its baseline and why no agent repaired it", () => {
  const step = {step:"tests",lane:"b1",visit:1,type:"check",revision:"bbbbbbbb"};
  const run = fold(start("flow"),event("step_started",step),event("check",{
    ...step,command:"python -m pytest",status:"FAIL",detail:"1 failed",name:"b1.tests",
    comparison:"Against aaaaaaaa · 1 test failed on both revisions",
    baseline:{revision:"aaaaaaaa",status:"FAIL",detail:"1 failed <script>"},
    repair_blocked:"access was denied on both revisions",test_loopback:3,
    existing:["FAILED test_app.py::test_a[<script>]"], new:["FAILED test_app.py::test_b"],
  }),event("step_finished",{...step,outcome:"error",detail:"1 failed"}));
  const html = timelineHTML(run,[],false);
  assert.match(html,/1 test failed on both revisions/);
  assert.match(html,/Automatic repair stopped because access was denied on both revisions/);
  assert.match(html,/3 local TCP connections/);
  assert.match(html,/test_app.py::test_a\[&#60;script&#62;\]/);
  assert.match(html,/Newly failing/);
  assert.doesNotMatch(html,/<script>/);
  assert.equal(html.match(/class="chat-event /g)?.length,1);
  assert.equal(canAccept(run),false);
  run.end = {state:"failed",ok:false,reason:"access was denied on both revisions"};
  const say = "Nothing in this run has changed since it stopped. Resume would run tests again on the same commit bbbbbbbb.";
  const summary = resultHTML(run, {resumable:true, resume:{same:true, say}}, null, {});
  assert.ok(summary.includes(say));
  assert.doesNotMatch(summary,/Accept changes/);
});
