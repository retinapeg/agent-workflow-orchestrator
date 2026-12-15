"""A made-up 111-agent swarm, held open for a while, to look at how the stage draws a crowd."""
import random, sys, time
from pathlib import Path
from agent_arena.events import EventLog

root = Path(sys.argv[1]); hold = float(sys.argv[2])
run = root / "20261214T180000Z-swarm-b1g111"
random.seed(7)
tree = [{"id": "lead", "role": "lead", "layer": 0, "parent": None, "provider": "claude", "model": "opus"},
        {"id": "lead:plan", "role": "plan", "layer": 0, "parent": "lead", "provider": "claude", "model": "opus"}]
MODELS = [("claude", "sonnet"), ("codex", "gpt-6.2-astra"), ("claude", "haiku"), ("codex", "gpt-6.2-sol")]
for s in range(1, 11):
    p, m = MODELS[s % 2]
    tree.append({"id": f"lead.{s}", "role": "sub-lead", "layer": 1, "parent": "lead", "provider": p, "model": m})
    tree.append({"id": f"lead.{s}:plan", "role": "plan", "layer": 1, "parent": f"lead.{s}", "provider": p, "model": m})
    for w in range(1, 11):
        p2, m2 = MODELS[(s + w) % 4]
        tree.append({"id": f"lead.{s}.{w}", "role": "worker", "layer": 2, "parent": f"lead.{s}", "provider": p2, "model": m2})
with EventLog(run / "events.jsonl") as log:
    log.emit("run", "run_started", mode="swarm", question="Read every module of the project and report what each one does, what it depends on and what is untested.", layers=[1, 10, 10], parallel=16, planned_calls=131, tree=tree)
    def start(i, row): log.emit(i, "agent_started", provider=row["provider"], model=row["model"], parent=row["parent"], access="read", system="", task="Your part of the survey.")
    def done(i, text, ok=True): log.emit(i, "agent_finished", ok=ok, text=text, error=None if ok else "the model stopped answering", calls=[{"input": 900, "output": 200}], cost_usd="0.012", duration_seconds=random.uniform(8, 40))
    rows = {r["id"]: r for r in tree}
    start("lead:plan", rows["lead:plan"]); done("lead:plan", '{"subtasks": []}')
    for s in range(1, 11):
        sid = f"lead.{s}"
        if s <= 8:
            start(sid + ":plan", rows[sid + ":plan"]); done(sid + ":plan", '{"subtasks": []}')
        elif s == 9:
            start(sid + ":plan", rows[sid + ":plan"])
        if s > 8: continue
        for w in range(1, 11):
            wid = f"{sid}.{w}"; roll = random.random()
            if s <= 3 or roll < 0.45:
                start(wid, rows[wid]); done(wid, f"Module {s}.{w}: reads the station files and has 4 tests.", ok=not (s == 2 and w == 7))
            elif roll < 0.8:
                start(wid, rows[wid]); log.emit(wid, "tool", name="Read", detail=f"/r/work/almanac/part{s}/mod{w}.py"); log.emit(wid, "text", text="Looking at what calls this module.")
        if s <= 3:
            start(sid, rows[sid]); done(sid, f"Team {s}: ten modules read. Two have no tests.")
    time.sleep(hold)
