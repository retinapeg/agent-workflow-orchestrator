"""Research and peer logs in Stage, with no live clients, real sign-in or user checkout."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

from team_exchange import trial
from workflows import HERE, app_server, environment

# A native stand-in is intentional. A shell script would require granting exec
# to its interpreter in the same profile which must deny shell tools.
CLIENT = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <spawn.h>
#include <sys/wait.h>
extern char **environ;
static int has(int argc, char **argv, char *key, char *value) {
    for (int i=1;i+1<argc;i++)
        if (!strcmp(argv[i],key) && !strcmp(argv[i+1],value)) return 1;
    return 0;
}
int main(int argc, char **argv) {
    if (argc<2 || getenv("ANTHROPIC_API_KEY") || getenv("CLAUDE_CODE_OAUTH_TOKEN")) return 5;
    if (!strcmp(argv[1],"--help")) {puts("--model <model> e.g. 'haiku' or 'sonnet'");return 0;}
    if (!getenv("CLAUDE_CODE_TMPDIR") || !getenv("TMPDIR") ||
        strcmp(getenv("CLAUDE_CODE_TMPDIR"),getenv("TMPDIR"))) return 10;
    if (!strcmp(argv[1],"auth")) {
        puts("{\"loggedIn\":true,\"authMethod\":\"claude.ai\","
             "\"apiProvider\":\"firstParty\",\"subscriptionType\":\"max\"}");
        return 0;
    }
    if (!has(argc,argv,"--tools","") || !has(argc,argv,"--max-turns","1") ||
        !has(argc,argv,"--mcp-config","{\"mcpServers\":{}}")) return 6;
    char *child[]={"/bin/echo","unexpected-exec",NULL};
    pid_t pid;
    if (posix_spawn(&pid,child[0],NULL,NULL,child,environ)==0) {waitpid(pid,NULL,0);return 7;}
    char input[8192]={0};
    fread(input,1,sizeof(input)-1,stdin);
    int first=strstr(input,"\"you\": \"p1\"")!=NULL;
    int again=strstr(input,"\"round\": 2")!=NULL;
    if (strstr(input,"task") || (strstr(input,"blue pencil")!=NULL)!=(first && again) ||
        (strstr(input,"How is the light?")!=NULL)!=(again || !first)) return 8;
    const char *value = first ?
        (again ? "{\"note\":\"The room got quieter.\"}" :
        "{\"note\":\"I found a blue pencil.\",\"message\":\"How is the light?\"}") :
        (again ? "{}" : "{\"message\":\"Soft enough to read by.\"}");
    usleep(first && !again ? 2600000 : 470000);
    puts("{\"type\":\"system\",\"subtype\":\"init\",\"tools\":[],\"mcp_servers\":[]}");
    puts("{\"type\":\"stream_event\",\"event\":{\"type\":\"message_start\","
         "\"message\":{\"id\":\"mock\"}}}");
    puts("{\"type\":\"stream_event\",\"event\":{\"type\":\"message_delta\","
         "\"usage\":{\"output_tokens\":15}}}");
    puts("{\"type\":\"assistant\",\"message\":{\"id\":\"mock\",\"model\":\"claude-fixture\","
         "\"usage\":{\"input_tokens\":41,\"output_tokens\":15}}}");
    printf("{\"type\":\"result\",\"subtype\":\"success\",\"result\":\"");
    for (const char *s=value; *s; s++) { if (*s=='"') putchar('\\'); putchar(*s); }
    puts("\",\"num_turns\":1,\"is_error\":false,\"total_cost_usd\":0.01}");
}
"""


def exercise(home: Path, shots: Path | None) -> None:
    team = home / "team"
    trial(team, "parallel")
    env = environment(home, "raise SystemExit(91)")
    source = home / "standin.c"
    source.write_text(CLIENT)
    # Only a synthetic keychain placeholder exists in this account.
    keychain = home / "Library/Keychains/login.keychain-db"
    keychain.parent.mkdir(parents=True)
    keychain.write_text("unused fixture")
    subprocess.run(["/usr/bin/cc", str(source), "-o", str(home / "bin/claude")], check=True)
    env["ANTHROPIC_API_KEY"] = "must-not-be-inherited"
    runs = home / "runs"
    # Include the engineering run log, leaving its project record out of this fresh home.
    shutil.copytree(team / "runs/parallel", runs / "parallel")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with app_server(home, env) as url:
        subprocess.run(
            ["node", str(HERE / "research.mjs"), url, str(home), str(port), str(shots or "")],
            timeout=100,
            check=True,
        )
    sessions = [
        json.loads(p.read_text()) for p in runs.glob("*/state.json") if p.parent.name != "parallel"
    ]
    assert len(sessions) == 2
    assert all(not s["repo"] and not s["spec"].get("repo") for s in sessions)
    assert sorted(s["spent"]["calls"] for s in sessions) == [1, 4]
    assert not (runs / "_context").exists()
    assert keychain.read_text() == "unused fixture"
    print(
        "Offline Research, billing isolation, group chat, notepads, controls and agent logs passed."
    )


if __name__ == "__main__":
    if os.environ.get("TEAM_LIVE") or sys.platform != "darwin" or not __debug__:
        raise SystemExit("Requires macOS with assertions enabled and TEAM_LIVE unset.")
    with tempfile.TemporaryDirectory(prefix="stage-notes-") as temp:
        exercise(Path(temp).resolve(), Path(sys.argv[1]).absolute() if len(sys.argv) > 1 else None)
