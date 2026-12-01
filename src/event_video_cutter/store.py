"""SQLite-backed storage for operator-console projects."""
import json
import secrets
import sqlite3
import threading
from datetime import datetime, timezone
from dataclasses import dataclass, field
from typing import Optional

from event_video_cutter.audio_post import DEFAULT_AUDIO


@dataclass
class Project:
    id: int
    source_file: str
    fade_seconds: float
    status: str
    proxy_path: Optional[str] = None
    annotate_id: Optional[str] = None
    rundown: list = field(default_factory=list)
    progress: int = 0
    parts: list = field(default_factory=list)
    audio: dict = field(default_factory=lambda: dict(DEFAULT_AUDIO))
    name: str = ""
    output_dir: str = ""
    output_signature: str = ""


_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_file TEXT NOT NULL,
    fade_seconds REAL NOT NULL,
    status TEXT NOT NULL,
    proxy_path TEXT,
    annotate_id TEXT,
    rundown TEXT,
    progress INTEGER,
    parts TEXT,
    audio TEXT,
    name TEXT,
    output_dir TEXT,
    output_signature TEXT
)
"""

_USERS_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY,
    salt TEXT NOT NULL,
    hash TEXT NOT NULL,
    iterations INTEGER NOT NULL,
    created_at TEXT
)
"""


def _row_to_project(row) -> Project:
    d = dict(row)
    d["rundown"] = json.loads(d.get("rundown") or "[]")
    d["progress"] = d.get("progress") or 0
    d["parts"] = json.loads(d.get("parts") or "[]")
    d["audio"] = json.loads(d["audio"]) if d.get("audio") else dict(DEFAULT_AUDIO)
    d["name"] = d.get("name") or ""
    d["output_dir"] = d.get("output_dir") or ""
    d["output_signature"] = d.get("output_signature") or ""
    return Project(**d)


class Store:
    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        # Serialises the read-modify-write cycle on the parts JSON. Background
        # transcode/publish/process threads and the request thread all mutate
        # the same parts array; without this lock their full-array rewrites
        # would clobber each other (lost updates).
        self._lock = threading.Lock()
        with self._conn() as conn:
            conn.execute(_SCHEMA)
            conn.execute(_USERS_SCHEMA)
            self._ensure_columns(conn)

    def _ensure_columns(self, conn) -> None:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(projects)")}
        if "annotate_id" not in cols:
            conn.execute("ALTER TABLE projects ADD COLUMN annotate_id TEXT")
        if "rundown" not in cols:
            conn.execute("ALTER TABLE projects ADD COLUMN rundown TEXT")
        if "progress" not in cols:
            conn.execute("ALTER TABLE projects ADD COLUMN progress INTEGER")
        if "parts" not in cols:
            conn.execute("ALTER TABLE projects ADD COLUMN parts TEXT")
        if "audio" not in cols:
            conn.execute("ALTER TABLE projects ADD COLUMN audio TEXT")
        if "name" not in cols:
            conn.execute("ALTER TABLE projects ADD COLUMN name TEXT")
        if "output_dir" not in cols:
            conn.execute("ALTER TABLE projects ADD COLUMN output_dir TEXT")
        if "output_signature" not in cols:
            conn.execute("ALTER TABLE projects ADD COLUMN output_signature TEXT")

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def create_project(
        self, source_file: str, fade_seconds: float, rundown: Optional[list] = None
    ) -> Project:
        with self._conn() as conn:
            cur = conn.execute(
                "INSERT INTO projects (source_file, fade_seconds, status, rundown) "
                "VALUES (?, ?, 'created', ?)",
                (source_file, fade_seconds, json.dumps(rundown or [])),
            )
            new_id = cur.lastrowid
        # get_project must run after the with-block commits, else a fresh
        # connection cannot see the just-inserted row.
        return self.get_project(new_id)

    def get_project(self, project_id: int) -> Project:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM projects WHERE id = ?", (project_id,)
            ).fetchone()
        if row is None:
            raise KeyError(f"No project {project_id}")
        return _row_to_project(row)

    def list_projects(self) -> list[Project]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM projects ORDER BY id").fetchall()
        return [_row_to_project(r) for r in rows]

    def update_project(self, project_id: int, **fields) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k} = ?" for k in fields)
        with self._conn() as conn:
            conn.execute(
                f"UPDATE projects SET {cols} WHERE id = ?",
                (*fields.values(), project_id),
            )

    def delete_project(self, project_id: int) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))

    # --- console login accounts -------------------------------------------------

    def get_user(self, username: str) -> Optional[dict]:
        """Return {username, salt, hash, iterations} for a login user, or None."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT username, salt, hash, iterations FROM users WHERE username = ?",
                (username,),
            ).fetchone()
        return dict(row) if row else None

    def upsert_user(self, username: str, rec: dict) -> None:
        """Create or update a login user's credentials. created_at is kept on update."""
        now = datetime.now(timezone.utc).isoformat()
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO users (username, salt, hash, iterations, created_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(username) DO UPDATE SET "
                "salt = excluded.salt, hash = excluded.hash, iterations = excluded.iterations",
                (username, rec["salt"], rec["hash"], int(rec["iterations"]), now),
            )

    def list_users(self) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT username, created_at FROM users ORDER BY username"
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_user(self, username: str) -> bool:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM users WHERE username = ?", (username,))
        return cur.rowcount > 0

    def create_project_multi(
        self, sources: list, fade_seconds: float,
        rundown: Optional[list] = None, audio: Optional[dict] = None,
    ) -> Project:
        parts = [
            {
                "part_id": secrets.token_urlsafe(6),
                "seq": i,
                "source_file": s,
                "proxy_path": None,
                "fps": None,
                "status": "created",
                "progress": 0,
            }
            for i, s in enumerate(sources)
        ]
        label = sources[0] if sources else ""
        with self._conn() as conn:
            cur = conn.execute(
                "INSERT INTO projects (source_file, fade_seconds, status, rundown, parts, audio) "
                "VALUES (?, ?, 'created', ?, ?, ?)",
                (
                    label, fade_seconds, json.dumps(rundown or []),
                    json.dumps(parts), json.dumps(audio or DEFAULT_AUDIO),
                ),
            )
            new_id = cur.lastrowid
        return self.get_project(new_id)

    def _save_parts(self, conn, project_id, parts) -> None:
        conn.execute(
            "UPDATE projects SET parts = ? WHERE id = ?",
            (json.dumps(parts), project_id),
        )

    def update_part(self, project_id: int, part_id: str, **fields) -> None:
        with self._lock:
            proj = self.get_project(project_id)
            for pt in proj.parts:
                if pt["part_id"] == part_id:
                    pt.update(fields)
            with self._conn() as conn:
                self._save_parts(conn, project_id, proj.parts)

    def add_part(self, project_id: int, source_file: str) -> str:
        with self._lock:
            proj = self.get_project(project_id)
            seq = max((pt["seq"] for pt in proj.parts), default=-1) + 1
            part_id = secrets.token_urlsafe(6)
            proj.parts.append(
                {
                    "part_id": part_id,
                    "seq": seq,
                    "source_file": source_file,
                    "proxy_path": None,
                    "fps": None,
                    "status": "created",
                    "progress": 0,
                }
            )
            with self._conn() as conn:
                self._save_parts(conn, project_id, proj.parts)
        return part_id

    def delete_part(self, project_id: int, part_id: str) -> None:
        with self._lock:
            proj = self.get_project(project_id)
            parts = [pt for pt in proj.parts if pt["part_id"] != part_id]
            with self._conn() as conn:
                self._save_parts(conn, project_id, parts)

    def set_parts_order(self, project_id: int, ordered_ids: list) -> None:
        with self._lock:
            proj = self.get_project(project_id)
            by_id = {pt["part_id"]: pt for pt in proj.parts}
            if sorted(ordered_ids) != sorted(by_id):
                # Refuse a partial/foreign id list: silently saving only the
                # listed parts would permanently drop every other part.
                raise ValueError(
                    "ordered_ids must be a permutation of the project's part ids"
                )
            new = []
            for i, pid in enumerate(ordered_ids):
                by_id[pid]["seq"] = i
                new.append(by_id[pid])
            with self._conn() as conn:
                self._save_parts(conn, project_id, new)

    def set_audio(self, project_id: int, audio: dict) -> None:
        """Replace the project's audio-processing config."""
        self.update_project(project_id, audio=json.dumps(audio))

    @staticmethod
    def project_status(proj: Project) -> str:
        """Roll up part statuses into a project-level status."""
        statuses = [pt["status"] for pt in proj.parts]
        if not statuses:
            return proj.status
        if any(s == "transcoding" for s in statuses):
            return "transcoding"
        if any(s == "error" for s in statuses):
            return "error"
        if all(s == "proxy_ready" for s in statuses):
            return "proxy_ready"
        return "created"
