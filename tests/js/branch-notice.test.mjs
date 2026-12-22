import assert from "node:assert/strict";
import { test } from "node:test";
import { proposalHTML } from "../../src/agent_arena/stage/conversation.mjs";
import { flowProposal } from "../../src/agent_arena/stage/composer.mjs";

const NOTICE = "practice is checked out, not main. The saved origin/main has 36 commits that this checkout lacks.";
const spec = {repo:"project",task:"Fix app",limits:{calls:3},nodes:[{kind:"build",model:"codex"}]};
const page = (proposal, draft = {}) => proposalHTML({proposal,repo:"project",text:spec.task,...draft}, null, {ready:true,input:""});

test("approval shows the branch notice directly above the button without blocking it", () => {
  const proposal = flowProposal({spec,branch_notice:NOTICE}, ["codex"]);
  assert.equal(proposal.ready, true);
  assert.deepEqual(proposal.problems, []);
  for (const html of [page(proposal), page({request:{mode:"build",repo:"project"},branch_notice:NOTICE}),
      page({request:{mode:"ask",cwd:"project",agents:"codex:x"},branch_notice:NOTICE}),
      page(proposal, {rechecked:"New plan."})]) {
    const at = html.indexOf(NOTICE);
    assert.ok(at > 0, "the notice is on the page");
    assert.ok(at < html.indexOf('data-do="start"'), "before the approve button");
    assert.ok(at > html.indexOf("New plan."), "after any reason the plan was refreshed");
  }
});

test("nothing is added when there is nothing to say, and branch names are escaped", () => {
  const quiet = page(flowProposal({spec}, ["codex"]));
  assert.doesNotMatch(quiet, /<p class="chat-warning">\s*<\/p>/);
  assert.doesNotMatch(quiet, /undefined|checked out/);
  const odd = page(flowProposal({spec,branch_notice:"<img src=x> is checked out, not main."}, ["codex"]));
  assert.match(odd, /&#60;img src=x&#62; is checked out/);
  assert.doesNotMatch(odd, /<img/);
});
