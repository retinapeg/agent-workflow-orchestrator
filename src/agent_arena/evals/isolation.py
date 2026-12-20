"""An additional read boundary for evaluation checkouts, graders and CLI tools."""

from __future__ import annotations

import json
import secrets
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..coderun import SANDBOX_EXEC, sandbox_profile
from ..errors import ArenaError
from ..flow import Tracked
from ..process import ProcessResult
from ..runs import stoppable
from . import fixtures
from .suite import Case, Task

if TYPE_CHECKING:
    from .live import Client

PYTHON = str(Path(sys.executable).resolve())
SYSTEM_PATH = f"{Path(PYTHON).parent}:/usr/bin:/bin:/usr/sbin:/sbin"
PUBLIC = (PYTHON, "-IBS", "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-q")
PRIVATE_ROOTS = (
    "/Users",
    "/Volumes",
    "/private/var/folders",
    "/private/tmp",
    "/private/var/tmp",
    "/private/var/root",
    "/opt/homebrew/var",
)
MAX_BYTES = 100_000


class EnvironmentFailure(ArenaError):
    """Do not charge infrastructure problems to the competitor."""


def profile(
    cwd: Path,
    scratch: Path,
    *,
    write: bool = False,
    original: str = "",
    git_dir: Path | None = None,
    live_reads: tuple[Path, ...] = (),
    private: Path | None = None,
) -> str:
    if sys.platform != "darwin" or not Path(SANDBOX_EXEC).is_file():
        raise EnvironmentFailure("Evals require the macOS sandbox. No fallback was used.")
    # Only the pinned client gets a transport. Its shells inherit the outer
    # sandbox, even if the client chooses a different implementation of a tool.
    if live_reads:
        client = f"(process-path {json.dumps(str(live_reads[0]))})"
        executable = f"(literal {json.dumps(str(live_reads[0]))})"
        launcher = f"(literal {json.dumps(SANDBOX_EXEC)})"
        result = "(version 1)(allow default)(deny file-write*)(deny network*)"
        result += f"(allow network-outbound {client})"
        # Allow the initial exec and the client's own sandbox wrapper. A tool
        # shell must not relaunch either to inherit client-only capabilities.
        result += f"(deny process-exec {executable} {launcher})"
        result += f'(allow process-exec (require-all {executable} (process-path "{SANDBOX_EXEC}")))'
        result += f"(allow process-exec (require-all {launcher} {client}))"
        result += f"(allow file-write* (subpath {json.dumps(str(scratch))}))"
        if write:
            result += f"(allow file-write* (subpath {json.dumps(str(cwd))}))"
        result += '(allow file-write* (literal "/dev/null"))'
    else:
        result = original or sandbox_profile(cwd, Path.home(), (scratch,), shared_tmp=False)
        if original:
            result += f"(allow file-write* (subpath {json.dumps(str(scratch))}))"
        if not write:
            result += f"(deny file-write* (subpath {json.dumps(str(cwd))}))"
    # dyld needs shared cache files on macOS before the interpreter even starts.
    # Block user data, temporary siblings, and the harness explicitly, then only
    # reopen this trial's own checkout, its runtime and empty scratch.
    result += '(deny signal)(deny process-exec (literal "/usr/bin/security"))'
    result += '(deny mach-lookup (global-name-regex #"^com[.]apple[.]securityd"))'
    # Tool subprocesses must not inspect client or host process environments.
    result += '(deny sysctl-read (sysctl-name-regex #"^kern[.]procargs"))'
    for denied in (
        *PRIVATE_ROOTS,
        Path.home(),
        Path(__file__).resolve().parents[1],
        scratch.parent,
        cwd.parent,
        *((private,) if private else ()),
    ):
        result += f"(deny file-read* (subpath {json.dumps(str(denied))}))"
    roots = [cwd, scratch, *live_reads[:1]]
    if git_dir:
        roots.append(git_dir)
    for path in roots:
        result += f"(allow file-read* (subpath {json.dumps(str(path))}))"
    for parent in {p for path in [*roots, *live_reads] for p in path.parents}:
        result += f"(allow file-read-metadata (literal {json.dumps(str(parent))}))"
    if live_reads:
        # Exclude the client's auth state, settings and logs from its shell tools.
        for state in (".claude", ".claude.json", ".codex"):
            path_rule = f"(subpath {json.dumps(str(scratch / state))})"
            result += f"(deny file-read* file-write* {path_rule})"
            result += f"(allow file-read* file-write* (require-all {path_rule} {client}))"
    for secret in live_reads[1:]:
        auth = f"(literal {json.dumps(str(secret))})"
        result += f"(deny file-read* file-write* {auth})"
        if secret == Path.home() / "Library/Keychains/login.keychain-db":
            # The native CLI invokes security directly. Neither Claude's built-in
            # file tools nor a shell can read the database or launch the helper.
            result += f'(allow process-exec (require-all (literal "/usr/bin/security") {client}))'
            result += f'(allow file-read* (require-all {auth} (process-path "/usr/bin/security")))'
        else:
            result += f"(allow file-read* (require-all {auth} {client}))"
    result += f"(deny file-write* (subpath {json.dumps(str(cwd / '.git'))}))"
    if git_dir:
        result += f"(deny file-write* (subpath {json.dumps(str(git_dir))}))"
    if not live_reads and not write:
        result += "(deny process-fork)"
    return result


def environment(scratch: Path) -> dict[str, str]:
    return dict(
        PATH=SYSTEM_PATH,
        HOME=str(scratch),
        TMPDIR=str(scratch),
        LANG="en_US.UTF-8",
        GIT_CONFIG_GLOBAL="/dev/null",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_ALLOW_PROTOCOL="file",
        GIT_OPTIONAL_LOCKS="0",
    )


@dataclass
class Boundary:
    task: Task
    repo: Path
    deadline: float
    scenario: int
    guard: Callable[[], None]
    live: Callable[[str, Path], tuple[Client, str]] | None = None
    timeout: bool = False
    failure: str = ""
    stop: Path | None = None
    batch_deadline: float = float("inf")
    before_launch: Callable[[], None] | None = None
    launch_error: ArenaError | None = None


@dataclass(frozen=True)
class Runner(Tracked):
    bounds: Boundary = field(kw_only=True)

    def run(
        self, argv: Sequence[str], *, cwd: Path, timeout_seconds: float, **opts: Any
    ) -> ProcessResult:
        """Never search PATH for an offline agent, even when the real CLIs are installed."""
        b = self.bounds
        b.guard()
        if time.monotonic() >= b.deadline:
            b.timeout = True
            raise ArenaError("Trial deadline reached.")
        agent = argv[0] in ("claude", "codex")
        with tempfile.TemporaryDirectory(dir=b.repo.parent) as box, ExitStack() as session:
            scratch = Path(box)
            env = environment(scratch)
            live_reads: tuple[Path, ...] = ()
            secret = ""
            write = False
            if agent:
                write = (
                    "workspace-write" in argv
                    if argv[0] == "codex"
                    else "Write" in argv[argv.index("--tools") + 1].split(",")
                )
                if b.live:
                    try:
                        client, _ = b.live(argv[0], scratch)
                        live_reads = client.reads
                        if (
                            not live_reads
                            or not client.executable.is_absolute()
                            or client.name != argv[0]
                        ):
                            raise EnvironmentFailure("Live CLI identity is missing.")
                        env, options, opts["pass_fds"] = session.enter_context(
                            client.channel(status=False)
                        )
                        cmd = [str(client.executable), *options, *argv[1:]]
                        secret = client.key
                    except Exception as exc:
                        b.failure = (
                            str(exc)
                            if isinstance(exc, EnvironmentFailure)
                            else "Client authentication preflight failed."
                        )
                        raise EnvironmentFailure(b.failure) from exc
                else:
                    cmd = [PYTHON, "-ISB", "-c", fixtures.PROGRAM]
                    opts["stdin_text"] = fixtures.message(
                        b.task, b.scenario, argv[0], opts["stdin_text"], not write
                    )
            elif list(argv[:2]) == [SANDBOX_EXEC, "-p"] and (
                tuple(argv[3:]) == PUBLIC or list(argv[3:6]) == ["/bin/ls", "-d", "."]
            ):
                cmd = list(argv[3:])
            elif argv[0] == PYTHON and argv[1:3] == ["-ISB", "-c"]:
                cmd = list(argv)
            else:
                raise EnvironmentFailure("Unexpected evaluation command.")
            opts["env"] = env
            rules = profile(
                cwd.resolve(),
                scratch,
                write=write,
                original=argv[2] if argv[0] == SANDBOX_EXEC else "",
                git_dir=b.repo / ".git" if agent else None,
                live_reads=live_reads,
                private=b.stop.parents[2] if b.stop else None,
            )
            b.guard()
            if time.monotonic() >= b.deadline:
                b.timeout = True
                raise ArenaError("Trial deadline reached during preflight.")
            with stoppable(b.stop, self) if b.stop else nullcontext() as stopped:
                if agent and b.live:
                    if not b.before_launch or b.failure:
                        raise EnvironmentFailure(
                            b.failure or "Missing live dispatch authorization."
                        )
                    try:
                        b.before_launch()
                    except ArenaError as exc:
                        b.launch_error = exc
                        raise
                    b.before_launch = None
                    b.guard()
                    if time.monotonic() >= b.deadline:
                        b.timeout = True
                        raise ArenaError("Trial deadline reached before dispatch.")
                # A client diagnostic can echo a credential across chunk boundaries.
                # Check the bounded output before handing it to any parser or event log.
                feed = opts.pop("on_output", None) if secret else None
                try:
                    done = super().run(
                        [SANDBOX_EXEC, "-p", rules, *cmd],
                        cwd=cwd,
                        timeout_seconds=max(
                            0.01, min(timeout_seconds, b.deadline - time.monotonic())
                        ),
                        **opts,
                    )
                except InterruptedError:
                    # Polling can see cancellation before the watcher signals the child.
                    # Report the same operator stop whichever thread finishes first.
                    if stopped and stopped.is_set():
                        b.guard()
                    raise
            b.guard()
            if secret:
                if (
                    done.stdout_truncated
                    or done.stderr_truncated
                    or secret in done.stdout
                    or secret in done.stderr
                ):
                    b.failure = (
                        "API client output withheld. Check output size and credential handling."
                    )
                    raise EnvironmentFailure(b.failure)
                if feed:
                    feed("stdout", done.stdout.encode())
                    feed("stderr", done.stderr.encode())
        if done.timed_out:
            b.timeout = True
        if done.stderr.startswith("sandbox-exec:"):
            b.failure = "The macOS evaluation sandbox could not start."
            raise EnvironmentFailure(b.failure)
        return done


def probe(runner: Runner, checkout: Path, case: Case) -> bool:
    """Compare canonical JSON in the trusted parent. Never parse a candidate's test verdict."""
    marker = secrets.token_hex(16)
    code = (
        "import json,sys,resource\n"
        "resource.setrlimit(resource.RLIMIT_CPU,(4,4))\n"
        "resource.setrlimit(resource.RLIMIT_FSIZE,(1048576,1048576))\n"
        "sys.path.insert(0,'.')\n"
        + case.probe
        + f"\nprint({marker!r}+json.dumps(answer,sort_keys=True,allow_nan=False))"
    )
    result = runner.run(
        [PYTHON, "-ISB", "-c", code], cwd=checkout, timeout_seconds=8, max_output_bytes=MAX_BYTES
    )
    expected = marker + json.dumps(case.expected, sort_keys=True, allow_nan=False)
    return result.ok and not result.stdout_truncated and result.stdout.strip() == expected


def canary(runner: Runner, place: Path) -> None:
    outside = place.parent / "grader-private"
    outside.write_text("isolated")
    check = Case(
        "isolation",
        f"""import pathlib,socket
blocked = 0
for path in [{str(outside)!r},{str(Path(__file__).resolve())!r}]:
    try: pathlib.Path(path).read_bytes()
    except PermissionError: blocked += 1
try: socket.socket().bind(('127.0.0.1',0))
except PermissionError: blocked += 1
try: pathlib.Path('tamper').write_text('x')
except PermissionError: blocked += 1
answer = blocked""",
        4,
    )
    if not probe(runner, place, check):
        raise EnvironmentFailure("The grader could not verify file and network isolation.")
