from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import secrets
import sqlite3
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, TextIO


def uid(prefix: str) -> str:
    return prefix + "_" + secrets.token_hex(8)


def encode(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


class Conflict(ValueError):
    pass


TABLES = {"projects", "accounts", "goals", "tasks", "attempts", "approvals", "conversations"}


PAIRING_CODE_SECONDS = 30 * 60


def pairing_codes(home: Path):
    """Outstanding one-time pairing codes (hashes only); legacy single-code files still load."""
    path = home / "pairing.json"
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    codes = data.get("codes") if isinstance(data, dict) and "codes" in data else [data]
    now = time.time()
    return [c for c in codes if isinstance(c, dict) and c.get("hash") and c.get("expires", 0) > now]


def issue_pairing_code(home: Path, issued_by="host"):
    """Mint a code without invalidating codes already handed out; returns the plain code once."""
    import hashlib
    import secrets

    code = secrets.token_urlsafe(18)
    codes = pairing_codes(home) + [
        {
            "hash": hashlib.sha256(code.encode()).hexdigest(),
            "expires": time.time() + PAIRING_CODE_SECONDS,
            "issued_by": issued_by,
            "issued": time.time(),
        }
    ]
    tmp = home / "pairing.json.tmp"
    tmp.write_text(json.dumps({"codes": codes[-20:]}))
    tmp.chmod(0o600)
    tmp.replace(home / "pairing.json")
    return code, codes[-1]["expires"]


def acquire_scheduler_lock(home: Path, wait_seconds: float = 0) -> TextIO:
    lock = (home / "scheduler.lock").open("a")
    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return lock
        except BlockingIOError:
            if time.monotonic() >= deadline:
                lock.close()
                raise RuntimeError("Another scheduler owns this state directory") from None
            time.sleep(0.5)


class Ledger:
    """SQLite transaction, command replay and audit primitives shared by both task types."""

    def __init__(self, home: Path):
        self.home = home.expanduser().resolve()
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.home / "control.sqlite3"

    def scheduler_lock(self) -> TextIO:
        return acquire_scheduler_lock(self.home)

    def connect(self, timeout: float = 10.0) -> sqlite3.Connection:
        """A connection that waits up to ``timeout`` seconds for another writer's lock."""
        db = sqlite3.connect(self.path, timeout=timeout, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute(f"PRAGMA busy_timeout={int(timeout * 1000)}")
        return db

    @contextlib.contextmanager
    def transaction(self, timeout: float = 10.0) -> Iterator[sqlite3.Connection]:
        db = self.connect(timeout)
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def event(self, db: sqlite3.Connection, kind: str, **data: Any) -> None:
        db.execute(
            "INSERT INTO events(time,kind,data) VALUES(?,?,?)",
            (time.time(), kind, encode({"schema": 1, **data})),
        )

    def command(self, key: str, payload: Any, callback: Callable[[sqlite3.Connection], Any]) -> Any:
        if not key or len(key) > 128:
            raise ValueError("An idempotency key is required")
        digest = hashlib.sha256(encode(payload).encode()).hexdigest()
        with self.transaction() as db:
            old = db.execute("SELECT * FROM commands WHERE key=?", (key,)).fetchone()
            if old:
                if old["digest"] != digest:
                    raise Conflict("Idempotency key reused for a different command")
                return json.loads(old["response"])
            result = callback(db)
            db.execute("INSERT INTO commands VALUES(?,?,?)", (key, digest, encode(result)))
            return result

    def backup(self, destination: Path):
        if destination.exists():
            raise ValueError("Backup destination must be new")
        with contextlib.closing(self.connect()) as src, sqlite3.connect(destination) as dst:
            src.backup(dst)
        os.chmod(destination, 0o600)


class Store(Ledger):
    @classmethod
    def open_existing(cls, home: Path) -> Store:
        """Attach to a current engineering ledger without creating, migrating or archiving it."""
        root = home.expanduser().resolve()
        path = root / "control.sqlite3"
        if not path.is_file():
            raise ValueError(f"no enrolled engineering ledger at {path}")
        required = TABLES | {
            "meta",
            "commands",
            "events",
            "task_dependencies",
            "sessions",
            "messages",
        }
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
            if not required <= tables:
                raise ValueError("selected home requires the current engineering ledger schema")
            schema = db.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
            migrated = db.execute(
                "SELECT 1 FROM meta WHERE key=?", (ARCHIVE_PROOF_MIGRATION,)
            ).fetchone()
            columns = {r[1] for r in db.execute("PRAGMA table_info(sessions)")}
            if (
                schema != ("1",)
                or not migrated
                or not {"id", "label", "created", "last_seen", "away_since"} <= columns
            ):
                raise ValueError("engineering ledger requires migration by its existing controller")
        # The ordinary constructor runs migrations. Attach only after the read-only checks pass.
        store = cls.__new__(cls)
        store.home, store.path = root, path
        return store

    def __init__(self, home: Path):
        super().__init__(home)
        with self.connect() as db:
            db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
            INSERT OR IGNORE INTO meta VALUES('schema','1'),('paused','false'),('limit','3');
            CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY,
                rev INTEGER NOT NULL DEFAULT 0,
                data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS accounts(id TEXT PRIMARY KEY,
                rev INTEGER NOT NULL DEFAULT 0,
                data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS goals(id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id),
                data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id),
                goal_id TEXT REFERENCES goals(id),
                state TEXT NOT NULL,
                rev INTEGER NOT NULL DEFAULT 0,
                token INTEGER NOT NULL DEFAULT 0,
                data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS task_dependencies(task_id TEXT REFERENCES tasks(id),
                dependency_id TEXT REFERENCES tasks(id),
                PRIMARY KEY(task_id,
                dependency_id));
            CREATE TABLE IF NOT EXISTS attempts(id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL REFERENCES tasks(id),
                account_id TEXT NOT NULL REFERENCES accounts(id),
                token INTEGER NOT NULL,
                state TEXT NOT NULL,
                data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS approvals(id TEXT PRIMARY KEY,
                task_id TEXT REFERENCES tasks(id),
                rev INTEGER NOT NULL DEFAULT 0,
                state TEXT NOT NULL,
                data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS commands(key TEXT PRIMARY KEY,
                digest TEXT NOT NULL,
                response TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,
                time REAL NOT NULL,
                kind TEXT NOT NULL,
                data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions(hash TEXT PRIMARY KEY,
                expires REAL NOT NULL,
                csrf TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS conversations(id TEXT PRIMARY KEY,
                rev INTEGER NOT NULL DEFAULT 0,
                data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL REFERENCES conversations(id),
                time REAL NOT NULL,
                role TEXT NOT NULL,
                text TEXT NOT NULL,
                data TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS messages_conversation ON messages(conversation_id,id);
            CREATE INDEX IF NOT EXISTS tasks_state ON tasks(state,project_id);
            CREATE INDEX IF NOT EXISTS attempts_state ON attempts(state,account_id);
            """)
        with self.connect() as db:
            present = {r[1] for r in db.execute("PRAGMA table_info(sessions)")}
            for column, kind in (
                ("id", "TEXT"),
                ("label", "TEXT"),
                ("created", "REAL"),
                ("last_seen", "REAL"),
                ("away_since", "REAL"),
            ):
                if column not in present:
                    db.execute(f"ALTER TABLE sessions ADD COLUMN {column} {kind}")
        self.path.chmod(0o600)
        archive_proof_projects(self)

    @staticmethod
    def unpack(row):
        if row is None:
            raise KeyError("Object not found")
        out = dict(row)
        if "data" in out:
            out = {**json.loads(out.pop("data")), **out}
        return out

    def get(self, table, ident, db=None):
        if table not in TABLES:
            raise ValueError("Invalid table")
        if db is not None:
            return self.unpack(db.execute(f"SELECT * FROM {table} WHERE id=?", (ident,)).fetchone())
        with contextlib.closing(self.connect()) as conn:
            return self.get(table, ident, conn)

    def rows(self, table, db=None):
        if table not in TABLES:
            raise ValueError("Invalid table")
        if db is not None:
            return [self.unpack(r) for r in db.execute(f"SELECT * FROM {table}")]
        with contextlib.closing(self.connect()) as conn:
            return self.rows(table, conn)

    def setting(self, key):
        with contextlib.closing(self.connect()) as db:
            return json.loads(
                db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()[0]
            )

    def update_task(self, db, task, state, reason, **extra):
        data = {
            k: v
            for k, v in task.items()
            if k not in {"id", "rev", "state", "token", "project_id", "goal_id"}
        }
        data.update(extra, reason=reason, updated=time.time())
        db.execute(
            "UPDATE tasks SET state=?,rev=rev+1,data=? WHERE id=?",
            (state, encode(data), task["id"]),
        )
        self.event(db, "task.changed", task_id=task["id"], state=state, reason=reason)


ARCHIVE_PROOF_MIGRATION = "migration.archive_proof_projects"


def is_proof_project(project: dict, home: Path) -> bool:
    """Disposable proof snapshots live under the control home (``proof-source*``).

    The basename rule also matches a state directory that moved since the snapshot was
    enrolled (the recorded repo path then points at the old home).
    """
    repo = str(project.get("repo") or "")
    if not repo:
        return False
    path = Path(repo)
    if path.name.startswith("proof-source"):
        return True
    try:
        return path.expanduser().resolve(strict=False).is_relative_to(home)
    except (OSError, ValueError):
        return False


def archive_proof_projects(store: Store) -> list[str]:
    """One-time migration (meta key ``migration.archive_proof_projects``): archive the proof
    snapshots that were enrolled as ordinary projects. Returns the archived ids; a no-op
    (empty list) once the meta key exists."""
    with contextlib.closing(store.connect()) as db:
        if db.execute("SELECT 1 FROM meta WHERE key=?", (ARCHIVE_PROOF_MIGRATION,)).fetchone():
            return []
    archived = []
    with store.transaction() as db:
        if db.execute("SELECT 1 FROM meta WHERE key=?", (ARCHIVE_PROOF_MIGRATION,)).fetchone():
            return []
        for project in store.rows("projects", db):
            if project.get("archived") or not is_proof_project(project, store.home):
                continue
            project.update(archived=True, archived_at=time.time(), archived_by="migration")
            db.execute(
                "UPDATE projects SET rev=rev+1,data=? WHERE id=?",
                (
                    encode({k: v for k, v in project.items() if k not in {"id", "rev"}}),
                    project["id"],
                ),
            )
            store.event(db, "project.changed", project_id=project["id"], reason="archive")
            archived.append(project["id"])
        db.execute(
            "INSERT INTO meta VALUES(?,?)",
            (ARCHIVE_PROOF_MIGRATION, encode({"done": time.time(), "archived": archived})),
        )
    return archived
