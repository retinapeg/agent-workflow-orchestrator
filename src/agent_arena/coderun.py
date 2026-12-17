"""Let agents run Python, without trusting what they write.

An agent asks for a computation by putting code in a fenced block whose first line is
````` ```python run `````. The orchestrator, not the model provider, runs it and shows the
agent what it printed. Because the loop lives here, it works the same for every provider,
including the API ones that have no tools of their own.

Code a model wrote is untrusted. It runs:

- in its own empty scratch directory, with a scrubbed environment and ``python -I``
- under a wall-clock limit, a CPU-time limit, an output cap and a file-size cap
- on macOS, inside the system sandbox: no network, no writing outside the scratch directory,
  and no reading of the usual credential directories

Only macOS has that last layer here. Anywhere else, running agent code has to be switched on
explicitly, because the only protection left is the limits above.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .errors import ArenaError
from .process import ProcessRunner, sanitized_environment

RUN_BLOCK = re.compile(r"```python[ \t]+run[ \t]*\r?\n(.*?)```", re.DOTALL)
MAX_OUTPUT_CHARS = 12_000
MAX_FILE_BYTES = 20_000_000
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
LIBRARIES = ("numpy", "scipy", "sympy", "mpmath", "networkx")

# Sets the limits, then runs the agent's file as __main__. Kept apart from the agent's code so
# a syntax error there is reported against its own line numbers.
LAUNCHER = """\
import resource, runpy, sys
cpu, size = int(sys.argv[1]), int(sys.argv[2])
resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
resource.setrlimit(resource.RLIMIT_FSIZE, (size, size))
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
sys.argv = ["main.py"]
runpy.run_path("main.py", run_name="__main__")
"""


@dataclass(frozen=True)
class CodeResult:
    exit_code: int | None
    timed_out: bool
    output: str
    seconds: float

    @property
    def summary(self) -> str:
        if self.timed_out:
            return f"timed out after {self.seconds:.0f}s"
        return f"exit code {self.exit_code}, {self.seconds:.1f}s"


def extract_run_block(text: str) -> str | None:
    """The last block the agent marked to run, or None. Unmarked code is never executed."""
    blocks = RUN_BLOCK.findall(text)
    return blocks[-1] if blocks and blocks[-1].strip() else None


def sandbox_profile(
    workdir: Path, home: Path, also: tuple[Path, ...] = (), *, shared_tmp: bool = True
) -> str:
    """macOS sandbox profile: no network, no secrets, writes only in the directories given.

    Later rules win, so the directories being worked in are allowed last: a work directory
    that happens to sit under a denied one (runs live in ``~/.team``) must stay usable.
    """
    working = [str(path.resolve()) for path in (workdir, *also)]
    profile = "(version 1)(allow default)(deny network*)(deny file-write*)"
    # Repository checks have their own writable TMPDIR. Keep unrelated /tmp files protected.
    for path in ("/private/tmp", "/tmp", "/dev/null") if shared_tmp else ("/dev/null",):
        profile += f"(allow file-write* (subpath {json.dumps(path)}))"
    for name in (
        ".ssh",
        ".aws",
        ".codex",
        ".claude",
        ".config",
        ".gnupg",
        ".netrc",
        ".docker",
        ".kube",
        ".team",
        ".local/share/agent-workflow-orchestrator/recovery",
        "Library/Keychains",
        "Library/Cookies",
        "Library/Application Support",
    ):
        profile += f"(deny file-read* (subpath {json.dumps(str(home / name))}))"
    # Tools that resolve their own path (Node does, before loading anything) stat every parent
    # directory. A parent inside a denied tree must therefore stay stat-able, though not listable.
    parents = sorted({str(parent) for path in working for parent in Path(path).parents})
    for parent in parents:
        profile += f"(allow file-read-metadata (literal {json.dumps(parent)}))"
    for path in working:
        profile += f"(allow file-read* file-write* (subpath {json.dumps(path)}))"
    return profile


class CodeRunner:
    """Runs one piece of agent-written Python at a time, each in a fresh scratch directory."""

    def __init__(
        self,
        *,
        python: str | None = None,
        timeout_seconds: int = 60,
        allow_unsandboxed: bool = False,
        platform: str = sys.platform,
        runner: ProcessRunner | None = None,
    ) -> None:
        self.python = python or sys.executable
        self.timeout_seconds = timeout_seconds
        self.sandboxed = platform == "darwin" and Path(SANDBOX_EXEC).exists()
        if not self.sandboxed and not allow_unsandboxed:
            raise ArenaError(
                "running agent-written code needs the macOS sandbox, which is not available "
                "here. To run it with only time, output and file-size limits, pass "
                "--allow-unsandboxed-code."
            )
        self._runner = runner or ProcessRunner()
        self._libraries: tuple[str, ...] | None = None

    @property
    def isolation(self) -> str:
        return "macOS sandbox" if self.sandboxed else "limits only, NOT sandboxed"

    def libraries(self) -> tuple[str, ...]:
        """Which of the usual scientific libraries the interpreter can import."""
        if self._libraries is None:
            probe = (
                "import importlib.util as u, json; "
                f"print(json.dumps([n for n in {list(LIBRARIES)!r} if u.find_spec(n)]))"
            )
            try:
                done = self._runner.run(
                    [self.python, "-I", "-c", probe],
                    cwd=Path(tempfile.gettempdir()),
                    timeout_seconds=30,
                    max_output_bytes=10_000,
                    env=sanitized_environment(("PATH", "LANG")),
                )
                found = json.loads(done.stdout) if done.ok else []
            except (OSError, ValueError, InterruptedError):
                found = []
            self._libraries = tuple(name for name in found if isinstance(name, str))
        return self._libraries

    def run(self, code: str) -> CodeResult:
        workdir = Path(tempfile.mkdtemp(prefix="team-code-"))
        try:
            (workdir / "main.py").write_text(code, encoding="utf-8")
            (workdir / "_launch.py").write_text(LAUNCHER, encoding="utf-8")
            argv = [
                self.python,
                "-I",
                "-B",
                "_launch.py",
                str(self.timeout_seconds),
                str(MAX_FILE_BYTES),
            ]
            if self.sandboxed:
                argv = [SANDBOX_EXEC, "-p", sandbox_profile(workdir, Path.home()), *argv]
            env = sanitized_environment(
                ("PATH", "LANG", "LC_ALL"),
                {"HOME": str(workdir), "TMPDIR": str(workdir), "MPLBACKEND": "Agg"},
            )
            try:
                done = self._runner.run(
                    argv,
                    cwd=workdir,
                    timeout_seconds=self.timeout_seconds,
                    max_output_bytes=MAX_OUTPUT_CHARS * 4,
                    env=env,
                )
            except OSError as exc:
                return CodeResult(None, False, f"could not start Python: {exc}", 0.0)
            output = done.stdout
            if done.stderr.strip():
                output += ("\n" if output and not output.endswith("\n") else "") + done.stderr
            output = output.replace(str(workdir) + "/", "").strip()
            if len(output) > MAX_OUTPUT_CHARS:
                half = MAX_OUTPUT_CHARS // 2
                output = f"{output[:half]}\n... [output cut] ...\n{output[-half:]}"
            return CodeResult(
                done.exit_code, done.timed_out, output or "(no output)", done.duration_seconds
            )
        finally:
            shutil.rmtree(workdir, ignore_errors=True)


def tool_instructions(runner: CodeRunner, rounds: int) -> str:
    libraries = runner.libraries()
    available = ", ".join(libraries) if libraries else "only the standard library"
    return f"""

You can run Python. To run code, put it in a fenced block whose first line is exactly
```python run
and you will be shown everything it prints, then asked to continue. Rules:
- Only what you print() comes back to you. Print the numbers you need, to full precision.
- Available libraries: {available}. There is no network and no access to other files.
- Each run is a fresh process limited to {runner.timeout_seconds} seconds; nothing carries \
over between runs, so each block must be complete.
- You have at most {rounds} runs. Put one run block in a reply, at the end of it.
- Prefer computing to guessing: if a number can be checked by a short calculation, check it.
When you have what you need, reply without a run block and give your answer."""
