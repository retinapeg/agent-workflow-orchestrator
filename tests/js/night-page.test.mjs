import assert from "node:assert/strict";
import { test } from "node:test";
import { sidebarHTML } from "../../src/agent_arena/stage/conversation.mjs";
import { SIZE, noteHeight } from "../../src/agent_arena/stage/layout.mjs";

test("while a run waits, its row says until when before anything else", () => {
  const until = new Date(2026, 11, 1, 3, 10).toISOString();
  const row = (run) => sidebarHTML({ projects: [], room: {}, runs: [
    { name: "one", title: "Fix it", state: "running", started: "2026-12-01T01:00:00Z", project: { name: "a-long-project-name" }, ...run },
  ] }, () => "2 h").match(/<small>([^<]*)<\/small>/)[1];
  assert.match(row({ waiting: { for: "tool", until } }), /^Waiting until \S+(?: [AP]M)? · a-long-project-name$/);
  assert.equal(row({ waiting: { for: "power" } }), "Waiting for the charger · a-long-project-name");
  assert.equal(row({}), "a-long-project-name · Working · 2 h");
});

test("a note in Advanced is tall enough for its text and its buttons", () => {
  const battery = "This Mac is on battery at 55%. The run waits for the charger before it starts. " +
    "“Start on battery” starts it now and waits once the battery is at 20%.";
  assert.equal(noteHeight({ text: "Short." }), SIZE.note[1]);
  assert.ok(noteHeight({ text: battery }) >= 44 + 6 * 15, "Six lines have room");
  assert.equal(noteHeight({ text: battery, actions: [{}] }) - noteHeight({ text: battery }), 34);
});
