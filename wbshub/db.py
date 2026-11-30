import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from . import clock, config

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


@contextmanager
def connect(path: Path | str | None = None):
    db_path = Path(path) if path else config.DB_PATH
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(path: Path | str | None = None) -> None:
    with connect(path) as conn:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(work_items)").fetchall()}
        migrations = {
            "execution_id": "TEXT",
            "execution_current": "INTEGER NOT NULL DEFAULT 0",
            "secondary_owner_member_id": "INTEGER REFERENCES members(id) ON DELETE SET NULL",
            "planned_duration": "INTEGER",
            "actual_start": "TEXT",
            "sort_order": "REAL",
            "baseline_start": "TEXT",
            "estimated_hours": "REAL",
            "remaining_hours": "REAL CHECK (remaining_hours >= 0)",
            "completion_criteria": "TEXT NOT NULL DEFAULT ''",
            "archived": "INTEGER NOT NULL DEFAULT 0",
        }
        for name, definition in migrations.items():
            if name not in columns:
                conn.execute(f"ALTER TABLE work_items ADD COLUMN {name} {definition}")
        for table, definitions in {
            "projects": {"scope": "TEXT NOT NULL DEFAULT ''"},
            "members": {"daily_capacity_hours": "REAL CHECK (daily_capacity_hours >= 0)"},
            "wbs_reviews": {
                "execution_id": "TEXT",
                "approved_at": "TEXT",
                "strategy": "TEXT NOT NULL DEFAULT ''",
                "review_group": "TEXT NOT NULL DEFAULT ''",
                "impact_scopes": "TEXT NOT NULL DEFAULT ''",
            },
        }.items():
            present = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
            for name, definition in definitions.items():
                if name not in present:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
        for project in conn.execute("SELECT id FROM projects").fetchall():
            if not conn.execute("SELECT 1 FROM wbs_baselines WHERE project_id=?", (project["id"],)).fetchone():
                rows = conn.execute("SELECT id,code,name,baseline_start AS planned_start,baseline_end AS planned_end FROM work_items "
                                    "WHERE project_id=?", (project["id"],)).fetchall()
                if any(row["planned_start"] or row["planned_end"] for row in rows):
                    conn.execute("INSERT INTO wbs_baselines(project_id,name,actor,created_at,snapshot_json) VALUES(?,?,?,?,?)",
                                 (project["id"], "移行前の基準計画", "migration", datetime.now().isoformat(), json.dumps([dict(row) for row in rows], ensure_ascii=False)))
        conn.execute(
            "INSERT INTO app_meta(key, value) VALUES('schema_version', '15') "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
        )






def reset(path: Path | str | None = None) -> None:
    db_path = Path(path) if path else config.DB_PATH
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(str(db_path) + suffix)
        if candidate.exists():
            candidate.unlink()
    init_db(db_path)






def log_audit(
    conn: sqlite3.Connection,
    project_id: int | None,
    actor: str,
    action: str,
    entity_type: str | None = None,
    entity_id: int | None = None,
    detail: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO audit_log(project_id, actor, action, entity_type, entity_id, detail_json, created_at) "
        "VALUES(?, ?, ?, ?, ?, ?, ?)",
        (project_id, actor, action, entity_type, entity_id, detail, clock.iso()),
    )
